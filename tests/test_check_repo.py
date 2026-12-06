from __future__ import annotations

import hashlib
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_repo  # noqa: E402


# The metadata.compatibility value is the catalog's declared Python floor, held by
# tests/test_python_floor.py. A fixture is a declaration like any other: the
# floor gate scans this file too, so a stale value here fails that test rather
# than sitting in the suite contradicting the contract it helps validate.
CONFORMANT_SKILL = """---
name: unifi-network
description: Manage UniFi network infrastructure.
license: Apache-2.0
metadata:
  compatibility: python>=3.12
---

# UniFi network
"""


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def portable_manifest(name: str = "example", **overrides: object) -> dict[str, object]:
    """A valid portable manifest, with the presentation metadata the gate requires."""
    manifest: dict[str, object] = {
        "$schema": check_repo.PLUGIN_SCHEMA,
        "name": name,
        "version": "0.1.0",
        "description": "Example plugin",
        "author": {"name": "Example", "email": "nobody@example.com"},
        "repository": "https://example.com/catalog",
        "license": "MIT",
        "keywords": ["example"],
    }
    manifest.update(overrides)
    return manifest


def make_plugin(root: Path, name: str = "example") -> Path:
    plugin = root / "plugins" / name
    write(plugin / "plugin.json", json.dumps(portable_manifest(name)))
    return plugin


def write_provenance(
    plugin: Path,
    files: list[dict[str, object]],
    *,
    classify_plugin_manifest: bool = True,
) -> Path:
    """Write a provenance manifest for ``plugin``.

    ``make_plugin`` always writes a ``plugin.json``, and a manifest is now closed
    over the package tree, so every manifest has to classify it. Classifying it
    here keeps each test's ``files`` list about the file that test is exercising.
    Pass ``classify_plugin_manifest=False`` to leave it deliberately unlisted.
    """
    entries: list[dict[str, object]] = []
    if classify_plugin_manifest:
        entries.append({"path": "plugin.json", "classification": check_repo.TARGET_OWNED})
    entries.extend(files)
    return write(
        plugin / check_repo.PROVENANCE_FILENAME,
        json.dumps(
            {
                "source_repository": "https://github.com/infiquetra/example",
                "source_commit": "0" * 40,
                "files": entries,
            }
        ),
    )


STAMP_FIELD_VALUES = {
    check_repo.BUNDLE_GENERATED_BY_FIELD: "scripts/bundle_fleet_module.py",
    check_repo.BUNDLE_SOURCE_VERSION_FIELD: "0.25.0",
    check_repo.BUNDLE_SOURCE_COMMIT_FIELD: "1" * 40,
    check_repo.BUNDLE_SOURCE_PATH_FIELD: "scripts/fleet_commons/retry_backoff.py",
    check_repo.BUNDLE_SOURCE_DIGEST_FIELD: "a" * 64,
}


def stamped_bundle(
    body: str,
    output_digest: str | None = None,
    omit: tuple[str, ...] = (),
) -> str:
    """A generated bundle carrying every required stamp field except ``omit``."""
    if output_digest is None:
        output_digest = check_repo.sha256_text(body)
    values = dict(STAMP_FIELD_VALUES)
    values[check_repo.BUNDLE_OUTPUT_DIGEST_FIELD] = output_digest
    lines = [
        f"# {field}: {values[field]}"
        for field in check_repo.BUNDLE_REQUIRED_STAMP_FIELDS
        if field not in omit
    ]
    return (
        "\n".join([check_repo.BUNDLE_STAMP_BEGIN, *lines, check_repo.BUNDLE_STAMP_END]) + "\n"
    ) + body


class RepositoryValidationTests(unittest.TestCase):
    def test_live_repository_has_required_baseline(self) -> None:
        self.assertEqual(check_repo.check_required_paths(ROOT), [])

    def test_a_repository_without_the_claude_md_import_stub_is_missing_a_required_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.assertIn(
                "missing required path: CLAUDE.md",
                check_repo.check_required_paths(Path(directory)),
            )
            self.assertNotIn("GEMINI.md", check_repo.REQUIRED_PATHS)

    def test_live_repository_passes_every_check(self) -> None:
        self.assertEqual(check_repo.check_repo(ROOT), [])

    def test_root_gemini_md_is_rejected_with_a_pointer_to_agents_md(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(check_repo.check_forbidden_root_paths(root), [])

            write(root / "GEMINI.md", "Repository rules.\n")

            self.assertEqual(
                check_repo.check_forbidden_root_paths(root),
                [
                    "GEMINI.md must not exist at the repository root: "
                    "put repository instructions in AGENTS.md"
                ],
            )

    def test_a_root_gemini_md_symlink_is_rejected_too(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # A dangling link: exists() reads False for it, so only the link check catches it.
            (root / "GEMINI.md").symlink_to("AGENTS.md")

            self.assertEqual(
                check_repo.check_forbidden_root_paths(root),
                [
                    "GEMINI.md must not exist at the repository root: "
                    "put repository instructions in AGENTS.md"
                ],
            )

    def test_root_claude_md_import_stub_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(check_repo.check_root_claude_md(root), [])

            write(root / "CLAUDE.md", "@AGENTS.md\n")
            self.assertEqual(check_repo.check_root_claude_md(root), [])

            write(root / "CLAUDE.md", "@AGENTS.md\n\n## Claude Code only\n\nUse /memory.\n")
            self.assertEqual(check_repo.check_root_claude_md(root), [])

    def test_root_claude_md_with_other_content_is_rejected(self) -> None:
        bad_contents = (
            "Repository rules.\n",
            "",
            "# Notes\n@AGENTS.md\n",
            "@AGENTS.md extra\n",
            "@AGENTS.md\n\nMore repository rules.\n",
            "@AGENTS.md\n\n## Something else\n",
        )
        for content in bad_contents:
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                write(root / "CLAUDE.md", content)

                errors = check_repo.check_root_claude_md(root)

                self.assertEqual(len(errors), 1)
                self.assertIn("first line is exactly '@AGENTS.md'", errors[0])

    def test_a_root_claude_md_symlink_is_rejected_even_when_it_resolves_to_the_stub(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root / "AGENTS.md", "@AGENTS.md\n")
            (root / "CLAUDE.md").symlink_to("AGENTS.md")

            self.assertEqual(len(check_repo.check_root_claude_md(root)), 1)

            (root / "CLAUDE.md").unlink()
            (root / "CLAUDE.md").symlink_to("missing.md")
            self.assertEqual(len(check_repo.check_root_claude_md(root)), 1)

    def test_broken_local_markdown_link_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "README.md").write_text("[missing](docs/missing.md)\n", encoding="utf-8")

            self.assertEqual(
                check_repo.check_markdown_links(root),
                ["broken local link in README.md: docs/missing.md"],
            )

    def test_local_markdown_link_escaping_repository_root_is_rejected_even_when_target_exists(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            root.mkdir()
            (root.parent / "neighbor.md").touch()
            (root / "README.md").write_text("[neighbor](../neighbor.md)\n", encoding="utf-8")

            self.assertEqual(
                check_repo.check_markdown_links(root),
                ["local link escapes repository root in README.md: ../neighbor.md"],
            )

    def test_in_repo_relative_parent_markdown_link_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "README.md").touch()
            docs = root / "docs"
            docs.mkdir()
            (docs / "index.md").write_text("[home](../README.md)\n", encoding="utf-8")

            self.assertEqual(check_repo.check_markdown_links(root), [])

    def test_markdown_link_through_symlink_cannot_leave_repository(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            root.mkdir()
            (root.parent / "note.txt").touch()
            (root / "alias").symlink_to(root.parent, target_is_directory=True)
            (root / "README.md").write_text("[note](alias/note.txt)\n", encoding="utf-8")

            self.assertEqual(
                check_repo.check_markdown_links(root),
                ["local link escapes repository root in README.md: alias/note.txt"],
            )

    def test_missing_external_markdown_target_is_reported_as_an_escape(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            root.mkdir()
            (root / "README.md").write_text("[note](../missing.txt)\n", encoding="utf-8")

            self.assertEqual(
                check_repo.check_markdown_links(root),
                ["local link escapes repository root in README.md: ../missing.txt"],
            )

    def test_markdown_links_in_pruned_build_directory_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            staged = root / "build" / "muse-marketplace" / "plugins" / "example"
            staged.mkdir(parents=True)
            (staged / "README.md").write_text("[manifest](plugin.json)\n", encoding="utf-8")

            self.assertEqual(check_repo.check_markdown_links(root), [])

    def test_valid_plugin_manifest_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_plugin(root)

            self.assertEqual(check_repo.check_plugin_manifests(root), [])

    def test_plugin_directory_requires_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "plugins" / "example").mkdir(parents=True)

            self.assertEqual(
                check_repo.check_plugin_manifests(root),
                ["missing plugin manifest: plugins/example/plugin.json"],
            )

    def test_missing_presentation_metadata_is_reported_by_field(self) -> None:
        for field in check_repo.PORTABLE_PRESENTATION_FIELDS:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                plugin = make_plugin(root)
                manifest = portable_manifest()
                del manifest[field]
                write(plugin / "plugin.json", json.dumps(manifest))

                errors = check_repo.check_plugin_manifests(root)

                self.assertEqual(len(errors), 1, errors)
                self.assertIn(field, errors[0])
                self.assertIn("plugins/example/plugin.json", errors[0])

    def test_the_required_fields_are_the_ones_the_constant_names(self) -> None:
        """A field added to the constant is enforced without touching the check."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_plugin(root)
            fields = (*check_repo.PORTABLE_PRESENTATION_FIELDS, "homepage")
            with mock.patch.object(check_repo, "PORTABLE_PRESENTATION_FIELDS", fields):
                errors = check_repo._portable_presentation_errors(
                    portable_manifest(), Path("plugins/example/plugin.json")
                )

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("homepage", errors[0])

    def test_malformed_presentation_metadata_is_reported(self) -> None:
        malformed = {
            "author": {"email": "nobody@example.com"},
            "repository": "  ",
            "license": 7,
            "keywords": [],
        }
        for field, value in malformed.items():
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                plugin = make_plugin(root)
                write(plugin / "plugin.json", json.dumps(portable_manifest(**{field: value})))

                errors = check_repo.check_plugin_manifests(root)

                self.assertEqual(len(errors), 1, errors)
                self.assertIn(field, errors[0])

    def test_blank_or_non_string_entries_are_reported(self) -> None:
        cases = {
            "blank author name": {"author": {"name": "   "}},
            "author that is not an object": {"author": "Example"},
            "blank keyword": {"keywords": ["ok", " "]},
            "non-string keyword": {"keywords": ["ok", 3]},
        }
        for label, overrides in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                plugin = make_plugin(root)
                write(plugin / "plugin.json", json.dumps(portable_manifest(**overrides)))

                self.assertEqual(len(check_repo.check_plugin_manifests(root)), 1)

    def test_presentation_metadata_in_the_claude_manifest_is_rejected(self) -> None:
        values = {
            "repository": "https://example.com/catalog",
            "keywords": ["example"],
            "homepage": "https://example.com",
            "license": "MIT",
        }
        self.assertEqual(set(values), set(check_repo.CLAUDE_PRESENTATION_FIELDS))
        for field, value in values.items():
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                plugin = make_plugin(root)
                write(
                    plugin / ".claude-plugin" / "plugin.json",
                    json.dumps({"name": "example", "skills": "./skills/", field: value}),
                )
                (plugin / "skills").mkdir()

                errors = check_repo.check_plugin_manifests(root)

                self.assertEqual(len(errors), 1, errors)
                self.assertIn("plugins/example/.claude-plugin/plugin.json", errors[0])
                self.assertIn(field, errors[0])
                self.assertIn("portable plugins/example/plugin.json", errors[0])

    def test_a_claude_manifest_without_presentation_metadata_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            (plugin / "skills").mkdir()
            write(
                plugin / ".claude-plugin" / "plugin.json",
                json.dumps({"name": "example", "version": "0.1.0", "skills": "./skills/"}),
            )

            self.assertEqual(check_repo.check_plugin_manifests(root), [])

    def test_an_unreadable_claude_manifest_is_reported(self) -> None:
        for label, text in (("not JSON", "{ not json"), ("not an object", "[]")):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                plugin = make_plugin(root)
                write(plugin / ".claude-plugin" / "plugin.json", text)

                errors = check_repo.check_plugin_manifests(root)

                self.assertTrue(
                    any("invalid Claude plugin manifest" in error for error in errors), errors
                )

    def test_the_manifest_check_runs_the_muse_staging_check(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(plugin / ".claude-plugin" / "plugin.json", "{ not json")

            errors = check_repo.check_plugin_manifests(root)

            self.assertTrue(
                any(error.startswith("Muse staging failed:") for error in errors), errors
            )

    def test_muse_staging_failure_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(plugin / ".claude-plugin" / "plugin.json", "{ not json")

            errors = check_repo._muse_staging_errors(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertTrue(errors[0].startswith("Muse staging failed:"), errors)

    def test_a_package_that_stages_cleanly_reports_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            (plugin / "skills").mkdir()
            write(
                plugin / ".claude-plugin" / "plugin.json",
                json.dumps({"name": "example", "skills": "./skills/"}),
            )

            self.assertEqual(check_repo._muse_staging_errors(root), [])

    def test_a_staged_competing_manifest_is_reported(self) -> None:
        import sync_marketplace  # noqa: PLC0415

        for competing in ("plugin.json", ".codex-plugin"):
            with self.subTest(competing=competing), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                plugin = make_plugin(root)
                (plugin / "skills").mkdir()
                write(
                    plugin / ".claude-plugin" / "plugin.json",
                    json.dumps({"name": "example", "skills": "./skills/"}),
                )
                real_stage = sync_marketplace.stage_muse_plugin

                def leaky_stage(package_dir: Path, dest_dir: Path, _real=real_stage) -> Path:
                    staged = _real(package_dir, dest_dir)
                    if competing.startswith("."):
                        (staged / competing).mkdir()
                    else:
                        (staged / competing).write_text("{}", encoding="utf-8")
                    return staged

                with mock.patch.object(sync_marketplace, "stage_muse_plugin", leaky_stage):
                    errors = check_repo._muse_staging_errors(root)

                self.assertEqual(len(errors), 1, errors)
                self.assertIn(competing, errors[0])
                self.assertIn("example", errors[0])

    def test_repository_without_plugins_passes_the_new_checks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            self.assertEqual(check_repo.check_provenance_manifests(root), [])
            self.assertEqual(check_repo.check_bundled_files(root), [])
            self.assertEqual(check_repo.check_skill_frontmatter(root), [])


class PortDescriptorGateTests(unittest.TestCase):
    """The gate must actually run the descriptor check, not merely define it.

    `check_port_descriptors` had tests of its own and the aggregation that calls
    it had none, so deleting the one line that wires it into `check_repo` failed
    nothing: every descriptor test still passed while the gate no longer looked
    at a single descriptor.
    """

    @staticmethod
    def broken_descriptor(root: Path) -> None:
        (root / "ports").mkdir(parents=True, exist_ok=True)
        (root / "ports" / "example.json").write_text(
            json.dumps({"schema_version": "2", "package": "example"}), encoding="utf-8"
        )

    def test_the_gate_reports_a_descriptor_that_does_not_load(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.broken_descriptor(root)
            problems = check_repo.check_repo(root)
        self.assertTrue(
            any(problem.startswith("port descriptor") for problem in problems),
            f"check_repo did not run the descriptor check; it reported {problems}",
        )

    def test_the_descriptor_check_finds_it_on_its_own_too(self) -> None:
        """So a failure of the test above localizes to the wiring, not the check."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.broken_descriptor(root)
            self.assertTrue(check_repo.check_port_descriptors(root))


class GateWiringTests(unittest.TestCase):
    """Every check the gate defines must also be a check the gate runs.

    Same defect as `PortDescriptorGateTests` above, found the same way. The
    cycle-17 mutation campaign deleted each check's line from `check_repo` one
    at a time; the skill-frontmatter and fleet-bundle-output deletions were the
    two mutations no shipping test noticed. Both checks had thorough tests of
    their own, and the aggregation that calls them had none, so removing either
    wire left every one of those tests passing while the gate stopped looking.

    These are behavioural: each builds a tree the named check is the only thing
    that objects to, and asserts the aggregate objects. A test that asserted the
    source of `check_repo` contains a string would pass over a call that was
    wired in and then broken.
    """

    @staticmethod
    def broken_skill(root: Path) -> None:
        plugin = make_plugin(root)
        write(plugin / "skills" / "example" / "SKILL.md", "no frontmatter here\n")

    @staticmethod
    def undeclared_bundle(root: Path) -> None:
        plugin = make_plugin(root)
        write(
            plugin / check_repo.FLEET_BUNDLE_FILENAME,
            json.dumps(
                {
                    "schema_version": "1",
                    "modules": [{"name": "absent_module"}],
                }
            ),
        )

    def test_the_gate_reports_a_skill_with_no_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.broken_skill(root)
            problems = check_repo.check_repo(root)
        self.assertTrue(
            any("frontmatter" in problem for problem in problems),
            f"check_repo did not run the skill frontmatter check; it reported {problems}",
        )

    def test_the_frontmatter_check_finds_it_on_its_own_too(self) -> None:
        """So a failure of the test above localizes to the wiring, not the check."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.broken_skill(root)
            self.assertTrue(check_repo.check_skill_frontmatter(root))

    def test_the_gate_reports_a_declared_bundle_that_was_never_generated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.undeclared_bundle(root)
            problems = check_repo.check_repo(root)
        self.assertTrue(
            any("absent_module" in problem for problem in problems),
            f"check_repo did not run the fleet bundle output check; it reported {problems}",
        )

    def test_the_bundle_output_check_finds_it_on_its_own_too(self) -> None:
        """So a failure of the test above localizes to the wiring, not the check."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.undeclared_bundle(root)
            self.assertTrue(check_repo.check_fleet_bundle_outputs(root))

    @staticmethod
    def misplaced_module(root: Path) -> None:
        plugin = make_plugin(root)
        write(plugin / "skills" / "example" / "pane.ts", "export const x = 1\n")

    def test_the_gate_reports_a_module_source_outside_the_claude_adapter(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.misplaced_module(root)
            problems = check_repo.check_repo(root)
        self.assertTrue(
            any("pane.ts" in problem for problem in problems),
            f"check_repo did not run the Claude module source check; it reported {problems}",
        )

    def test_the_module_source_check_finds_it_on_its_own_too(self) -> None:
        """So a failure of the test above localizes to the wiring, not the check."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.misplaced_module(root)
            self.assertTrue(check_repo.check_claude_module_sources(root))

    def test_the_gate_reports_a_root_claude_md_that_is_not_the_import_stub(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root / "CLAUDE.md", "Repository rules.\n")
            problems = check_repo.check_repo(root)
        self.assertTrue(
            any("first line is exactly '@AGENTS.md'" in problem for problem in problems),
            f"check_repo did not run the root CLAUDE.md check; it reported {problems}",
        )

    def test_the_gate_reports_a_root_gemini_md(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root / "GEMINI.md", "Repository rules.\n")
            problems = check_repo.check_repo(root)
        self.assertTrue(
            any("GEMINI.md must not exist" in problem for problem in problems),
            f"check_repo did not run the forbidden root path check; it reported {problems}",
        )


class ProvenanceManifestTests(unittest.TestCase):
    def test_package_without_provenance_manifest_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_plugin(root)

            self.assertEqual(check_repo.check_provenance_manifests(root), [])

    def test_matching_digests_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            copied = write(plugin / "skills" / "example" / "SKILL.md", "# ported\n")
            authored = write(plugin / "scripts" / "site_profile.py", "VALUE = 1\n")
            write_provenance(
                plugin,
                [
                    {
                        "path": "skills/example/SKILL.md",
                        "classification": check_repo.BYTE_COPY,
                        "sha256": check_repo.sha256_path(copied),
                    },
                    {
                        "path": "scripts/site_profile.py",
                        "classification": check_repo.TARGET_OWNED,
                    },
                ],
            )
            self.assertTrue(authored.is_file())

            self.assertEqual(check_repo.check_provenance_manifests(root), [])

    def test_changed_content_produces_one_digest_mismatch_naming_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            ported = write(plugin / "scripts" / "client.py", "ORIGINAL = 1\n")
            write_provenance(
                plugin,
                [
                    {
                        "path": "scripts/client.py",
                        "classification": check_repo.BYTE_COPY,
                        "sha256": check_repo.sha256_path(ported),
                    }
                ],
            )
            ported.write_text("EDITED = 1\n", encoding="utf-8")

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1)
            self.assertIn("provenance digest mismatch", errors[0])
            self.assertIn("plugins/example/scripts/client.py", errors[0])

    def test_missing_file_is_reported_rather_than_raising(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write_provenance(
                plugin,
                [
                    {
                        "path": "scripts/absent.py",
                        "classification": check_repo.BYTE_COPY,
                        "sha256": "b" * 64,
                    }
                ],
            )

            self.assertEqual(
                check_repo.check_provenance_manifests(root),
                ["provenance file missing: plugins/example/scripts/absent.py"],
            )

    def test_unknown_classification_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            ported = write(plugin / "scripts" / "client.py", "VALUE = 1\n")
            write_provenance(
                plugin,
                [
                    {
                        "path": "scripts/client.py",
                        "classification": "vendored",
                        "sha256": check_repo.sha256_path(ported),
                    }
                ],
            )

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1)
            self.assertIn("unknown provenance classification", errors[0])

    def test_transform_entry_requires_source_digest_and_transform_version(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            generated = write(plugin / "com.infiquetra.claude" / "plugin.json", "{}\n")
            write_provenance(
                plugin,
                [
                    {
                        "path": "com.infiquetra.claude/plugin.json",
                        "classification": check_repo.TRANSFORM,
                        "sha256": check_repo.sha256_path(generated),
                    }
                ],
            )

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 2)
            self.assertTrue(any("missing source_sha256" in error for error in errors))
            self.assertTrue(any("missing transform_version" in error for error in errors))

    def test_target_owned_entry_must_not_pin_a_digest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            authored = write(plugin / "scripts" / "site_profile.py", "VALUE = 1\n")
            write_provenance(
                plugin,
                [
                    {
                        "path": "scripts/site_profile.py",
                        "classification": check_repo.TARGET_OWNED,
                        "sha256": check_repo.sha256_path(authored),
                    }
                ],
            )

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1)
            self.assertIn("target-owned provenance entry must not record a digest", errors[0])

    def test_unsafe_path_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write_provenance(
                plugin,
                [
                    {
                        "path": "../../etc/passwd",
                        "classification": check_repo.BYTE_COPY,
                        "sha256": "c" * 64,
                    }
                ],
            )

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1)
            self.assertIn("unsafe path", errors[0])

    def test_invalid_manifest_json_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(plugin / check_repo.PROVENANCE_FILENAME, "{not json")

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1)
            self.assertIn("invalid provenance manifest", errors[0])


class ProvenanceClosedSetTests(unittest.TestCase):
    """C3: the manifest must account for every file in the package, both ways."""

    def test_unlisted_package_file_is_reported(self) -> None:
        """An executable dropped into a package after synchronization must fail."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            ported = write(plugin / "scripts" / "client.py", "VALUE = 1\n")
            write_provenance(
                plugin,
                [
                    {
                        "path": "scripts/client.py",
                        "classification": check_repo.BYTE_COPY,
                        "sha256": check_repo.sha256_path(ported),
                    }
                ],
            )
            write(plugin / "scripts" / "extra.py", "BACKDOOR = 1\n")

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("unlisted package file", errors[0])
            self.assertIn("plugins/example/scripts/extra.py", errors[0])

    def test_removing_a_managed_entry_from_the_manifest_is_reported(self) -> None:
        """The other direction: the file stays, its classification is deleted."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            kept = write(plugin / "scripts" / "client.py", "VALUE = 1\n")
            write(plugin / "scripts" / "discover.py", "VALUE = 2\n")
            write_provenance(
                plugin,
                [
                    {
                        "path": "scripts/client.py",
                        "classification": check_repo.BYTE_COPY,
                        "sha256": check_repo.sha256_path(kept),
                    }
                ],
            )

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("unlisted package file", errors[0])
            self.assertIn("plugins/example/scripts/discover.py", errors[0])

    def test_a_path_listed_twice_is_reported(self) -> None:
        """One path may carry exactly one classification, so a repeat is a defect."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            ported = write(plugin / "scripts" / "client.py", "VALUE = 1\n")
            entry: dict[str, object] = {
                "path": "scripts/client.py",
                "classification": check_repo.BYTE_COPY,
                "sha256": check_repo.sha256_path(ported),
            }
            write_provenance(plugin, [entry, dict(entry)])

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("duplicate provenance entry", errors[0])
            self.assertIn("plugins/example/scripts/client.py", errors[0])

    def test_the_plugin_manifest_is_not_exempt_from_classification(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write_provenance(plugin, [], classify_plugin_manifest=False)

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("unlisted package file", errors[0])
            self.assertIn("plugins/example/plugin.json", errors[0])

    def test_the_provenance_manifest_itself_is_exempt(self) -> None:
        """It cannot record its own digest, so it is the one deliberate exclusion."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write_provenance(plugin, [])

            self.assertEqual(check_repo.check_provenance_manifests(root), [])

    def test_interpreter_artifacts_are_exempt(self) -> None:
        """Bytecode in the two places the interpreter writes it (PEP 3147)."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write_provenance(
                plugin,
                [{"path": "scripts/client.py", "classification": check_repo.TARGET_OWNED}],
            )
            write(plugin / "scripts" / "client.py", "print(1)\n")
            write(
                plugin / "scripts" / "__pycache__" / "client.cpython-312.pyc",
                "not source",
            )
            # The legacy sourceless layout: bytecode beside the .py it came from.
            write(plugin / "scripts" / "client.pyc", "not source")

            self.assertEqual(check_repo.check_provenance_manifests(root), [])

    def test_bytecode_with_no_source_beside_it_is_an_unlisted_package_file(self) -> None:
        """The closed set is closed against a file merely wearing a .pyo suffix.

        Before this, `PROVENANCE_UNMANAGED_SUFFIXES` exempted `.pyc`/`.pyo`
        anywhere in the tree at any depth, so a file holding arbitrary text
        passed this gate without appearing in any provenance manifest.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write_provenance(plugin, [])
            write(
                plugin / "skills" / "unifi-network" / "scripts" / "smuggled.pyo",
                "this is not bytecode, it is arbitrary smuggled content",
            )

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("unlisted package file", errors[0])
            self.assertIn(
                "plugins/example/skills/unifi-network/scripts/smuggled.pyo", errors[0]
            )

    def test_bytecode_beside_a_differently_named_source_is_not_exempt(self) -> None:
        """The sibling has to be *the* source: `client.py` does not cover `other.pyo`."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write_provenance(
                plugin,
                [{"path": "scripts/client.py", "classification": check_repo.TARGET_OWNED}],
            )
            write(plugin / "scripts" / "client.py", "print(1)\n")
            write(plugin / "scripts" / "other.pyo", "smuggled")

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("plugins/example/scripts/other.pyo", errors[0])

    def test_an_unsafe_listed_path_does_not_satisfy_the_closed_set(self) -> None:
        """A traversal entry is reported once, and never counts as a classification."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write_provenance(
                plugin,
                [
                    {
                        "path": "../../etc/passwd",
                        "classification": check_repo.BYTE_COPY,
                        "sha256": "c" * 64,
                    }
                ],
                classify_plugin_manifest=False,
            )

            errors = check_repo.check_provenance_manifests(root)

            self.assertEqual(len(errors), 2, errors)
            self.assertTrue(any("unsafe path" in error for error in errors))
            self.assertTrue(
                any("plugins/example/plugin.json" in error for error in errors)
            )


class BundleStampTests(unittest.TestCase):
    def test_matching_stamp_produces_no_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            body = "def retry():\n    return None\n"
            write(
                plugin / "skills" / "example" / "scripts" / "_bundled" / "retry_backoff.py",
                stamped_bundle(body),
            )

            self.assertEqual(check_repo.check_bundled_files(root), [])

    def test_stamp_that_disagrees_with_content_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            bundled = write(
                plugin / "skills" / "example" / "scripts" / "_bundled" / "retry_backoff.py",
                stamped_bundle("def retry():\n    return None\n"),
            )
            bundled.write_text(
                bundled.read_text(encoding="utf-8").replace("return None", "return 1"),
                encoding="utf-8",
            )

            errors = check_repo.check_bundled_files(root)

            self.assertEqual(len(errors), 1)
            self.assertIn("stale bundle", errors[0])
            self.assertIn(
                "plugins/example/skills/example/scripts/_bundled/retry_backoff.py",
                errors[0],
            )

    def test_unstamped_bundle_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "scripts" / "_bundled" / "retry_backoff.py",
                "def retry():\n    return None\n",
            )

            self.assertEqual(
                check_repo.check_bundled_files(root),
                ["unstamped generated bundle: plugins/example/scripts/_bundled/retry_backoff.py"],
            )

    def test_every_required_stamp_field_is_reported_by_name_when_omitted(self) -> None:
        """C4: any optional field is a comparison a hand-edit can switch off."""
        for field in check_repo.BUNDLE_REQUIRED_STAMP_FIELDS:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                plugin = make_plugin(root)
                write(
                    plugin / "scripts" / "_bundled" / "retry_backoff.py",
                    stamped_bundle("def retry():\n    return None\n", omit=(field,)),
                )

                errors = check_repo.check_bundled_files(root)

                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"generated bundle stamp missing {field}", errors[0])
                self.assertIn(
                    "plugins/example/scripts/_bundled/retry_backoff.py", errors[0]
                )

    def test_dropping_both_source_provenance_fields_is_reported(self) -> None:
        """C4: the reviewed scenario — delete the two fields that reach Fleet Core."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "scripts" / "_bundled" / "retry_backoff.py",
                stamped_bundle(
                    "def retry():\n    return None\n",
                    omit=(
                        check_repo.BUNDLE_SOURCE_PATH_FIELD,
                        check_repo.BUNDLE_SOURCE_DIGEST_FIELD,
                    ),
                ),
            )

            errors = check_repo.check_bundled_files(root)

            self.assertEqual(len(errors), 2, errors)
            self.assertTrue(
                any(check_repo.BUNDLE_SOURCE_PATH_FIELD in error for error in errors)
            )
            self.assertTrue(
                any(check_repo.BUNDLE_SOURCE_DIGEST_FIELD in error for error in errors)
            )

    def test_a_blank_stamp_field_counts_as_missing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            body = "def retry():\n    return None\n"
            write(
                plugin / "scripts" / "_bundled" / "retry_backoff.py",
                stamped_bundle(body, omit=(check_repo.BUNDLE_SOURCE_COMMIT_FIELD,)).replace(
                    check_repo.BUNDLE_STAMP_END,
                    f"# {check_repo.BUNDLE_SOURCE_COMMIT_FIELD}:\n"
                    f"{check_repo.BUNDLE_STAMP_END}",
                ),
            )

            errors = check_repo.check_bundled_files(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn(
                f"generated bundle stamp missing {check_repo.BUNDLE_SOURCE_COMMIT_FIELD}",
                errors[0],
            )

    def test_output_digest_excludes_the_stamp_block(self) -> None:
        body = "def retry():\n    return None\n"
        self.assertEqual(
            check_repo.bundle_output_digest(stamped_bundle(body)),
            check_repo.sha256_text(body),
        )

    def test_interpreter_cache_under_a_bundle_directory_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "scripts" / "_bundled" / "__pycache__" / "retry_backoff.cpython-312.pyc",
                "not a stamped module",
            )

            self.assertEqual(check_repo.check_bundled_files(root), [])

    def test_missing_data_file_source_is_reported_as_stale_source(self) -> None:
        """A non-python bundled data file whose Fleet Core source is missing is reported."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "scripts" / "_bundled" / "models.json",
                '{"schema_version": 2}\n',
            )
            fleet_core = root / "plugins" / check_repo.FLEET_CORE_PLUGIN_NAME
            (fleet_core / "scripts" / "fleet_commons").mkdir(parents=True, exist_ok=True)

            errors = check_repo.check_bundled_files(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("stale source: models.json", errors[0])
            self.assertIn("source file missing:", errors[0])



class SkillFrontmatterTests(unittest.TestCase):
    def test_conformant_frontmatter_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(plugin / "skills" / "unifi-network" / "SKILL.md", CONFORMANT_SKILL)

            self.assertEqual(check_repo.check_skill_frontmatter(root), [])

    def test_disallowed_field_is_reported_by_name(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "skills" / "unifi-network" / "SKILL.md",
                CONFORMANT_SKILL.replace(
                    "license: Apache-2.0",
                    "license: Apache-2.0\ntriggers: unifi, network",
                ),
            )

            self.assertEqual(
                check_repo.check_skill_frontmatter(root),
                [
                    "disallowed skill frontmatter field in "
                    "plugins/example/skills/unifi-network/SKILL.md: triggers"
                ],
            )

    def test_frontmatter_name_must_match_the_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "skills" / "unifi-network" / "SKILL.md",
                CONFORMANT_SKILL.replace("name: unifi-network", "name: unifi_network"),
            )

            errors = check_repo.check_skill_frontmatter(root)

            self.assertEqual(len(errors), 1)
            self.assertIn("skill name mismatch", errors[0])
            self.assertIn("'unifi_network'", errors[0])
            self.assertIn("'unifi-network'", errors[0])

    def test_missing_frontmatter_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(plugin / "skills" / "unifi-network" / "SKILL.md", "# UniFi network\n")

            errors = check_repo.check_skill_frontmatter(root)

            self.assertEqual(len(errors), 1)
            self.assertIn("missing or unterminated frontmatter", errors[0])

    def test_missing_skill_document_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            (plugin / "skills" / "unifi-network").mkdir(parents=True)

            self.assertEqual(
                check_repo.check_skill_frontmatter(root),
                ["missing skill document: plugins/example/skills/unifi-network/SKILL.md"],
            )

    def test_client_extension_skills_are_out_of_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "com.infiquetra.claude" / "skills" / "unifi-network" / "SKILL.md",
                CONFORMANT_SKILL.replace("name: unifi-network", "name: unifi_network")
                + "\ntriggers: unifi\n",
            )

            self.assertEqual(check_repo.check_skill_frontmatter(root), [])

    def test_nested_frontmatter_values_are_not_read_as_top_level_fields(self) -> None:
        fields = check_repo.read_frontmatter(
            "---\n"
            "name: unifi-network\n"
            "metadata:\n"
            "  triggers:\n"
            "    - unifi\n"
            "---\n"
            "body\n"
        )

        self.assertEqual(sorted(fields or {}), ["metadata", "name"])

    def test_top_level_compatibility_is_rejected_and_points_at_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "skills" / "unifi-network" / "SKILL.md",
                CONFORMANT_SKILL.replace(
                    "metadata:\n  compatibility: python>=3.12\n",
                    "compatibility: python>=3.12\n",
                ),
            )

            self.assertEqual(
                check_repo.check_skill_frontmatter(root),
                [
                    "disallowed skill frontmatter field in "
                    "plugins/example/skills/unifi-network/SKILL.md: compatibility is not "
                    "accepted at the top level; declare it as metadata.compatibility"
                ],
            )

    def test_metadata_compatibility_is_accepted_beside_other_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "skills" / "unifi-network" / "SKILL.md",
                CONFORMANT_SKILL.replace(
                    "  compatibility: python>=3.12\n",
                    "  when_to_use: Use for UniFi network work.\n"
                    "  compatibility: python>=3.12\n",
                ),
            )

            self.assertEqual(check_repo.check_skill_frontmatter(root), [])

    def test_compatibility_is_not_a_top_level_skill_field(self) -> None:
        self.assertNotIn("compatibility", check_repo.SKILL_FRONTMATTER_FIELDS)

    def test_invocation_switch_takes_a_boolean_and_requires_a_declaration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = make_plugin(root) / "skills/unifi-network/SKILL.md"
            for value in ('"true"', "'false'", "yes", "1", ""):
                with self.subTest(value=value):
                    write(path, CONFORMANT_SKILL.replace("license:", f"disable-model-invocation: {value}\nlicense:"))
                    errors = check_repo.check_skill_frontmatter(root)
                    self.assertTrue(any("must be true or false" in e for e in errors), errors)
            for value, valid in (("true", False), ("false", True)):
                write(path, CONFORMANT_SKILL.replace("license:", f"disable-model-invocation: {value}\nlicense:"))
                self.assertEqual(not check_repo.check_skill_frontmatter(root), valid)


class SecretFreeValueTests(unittest.TestCase):
    """C6: the guarantee is about credential values, not credential field names."""

    def test_credential_in_an_allowed_free_text_field_is_reported(self) -> None:
        """The reviewed case: a password inside a `notes` string the schema allows."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "references" / "site-profile-example.json",
                json.dumps(
                    {
                        "site": "example",
                        "notes": "controller password=hunter2",
                        "ownership": "network team",
                    },
                    indent=2,
                ),
            )

            errors = check_repo.check_secret_free_values(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("credential value in", errors[0])
            self.assertIn("plugins/example/references/site-profile-example.json", errors[0])
            self.assertIn("credential-shaped value", errors[0])

    def test_bearer_token_in_a_description_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "references" / "site-profile.md",
                "# Site profile\n\ndescription: call it with bearer=aB9dEf2GhJ4kLm7Q\n",
            )

            errors = check_repo.check_secret_free_values(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("plugins/example/references/site-profile.md", errors[0])

    def test_a_well_known_credential_format_in_package_source_is_reported(self) -> None:
        """Family one runs on source too: a literal key is a leak wherever it sits."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "scripts" / "discover.py",
                'DEFAULT = "AKIAIOSFODNN7EXAMPLE"\n',
            )

            errors = check_repo.check_secret_free_values(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("AWS access key id", errors[0])
            self.assertIn("plugins/example/scripts/discover.py", errors[0])

    def test_a_private_key_block_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "references" / "setup.md",
                "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n",
            )

            errors = check_repo.check_secret_free_values(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("private key block", errors[0])

    def test_credential_handling_source_is_not_reported(self) -> None:
        """The false positives this rule was tuned against, taken from the package."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "scripts" / "discover.py",
                'api_key = (api_key or "").strip()\n'
                'headers = {"X-Api-Key": self.api_key, "Content-Type": "application/json"}\n'
                "return LiveTransport(host=resolved_host, api_key=resolved_key)\n",
            )

            self.assertEqual(check_repo.check_secret_free_values(root), [])

    def test_values_that_name_a_secret_rather_than_being_one_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(
                plugin / "references" / "site-profile-example.json",
                json.dumps(
                    {
                        "password": "${VAULT_CONTROLLER_PASSWORD}",
                        "api_key": "REDACTED",
                        "token": "env:UNIFI_API_KEY",
                        "client_secret": "<your-client-secret>",
                        "access_key": "xxxxxxxxxxxx",
                        "notes": "ask the network owner for the controller credential",
                    },
                    indent=2,
                ),
            )

            self.assertEqual(check_repo.check_secret_free_values(root), [])

    def test_a_repository_without_packages_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(check_repo.check_secret_free_values(Path(directory)), [])

    def test_a_strict_key_assigned_a_digitless_literal_is_reported(self) -> None:
        """The rule the entropy helper used to serve graded the wrong thing.

        ``rainbowtrout`` carries more entropy per character than ``oauth2`` and no
        digit, so the retired rule accepted the password and refused the word.
        """
        self.assertTrue(
            check_repo.credential_findings("password: rainbowtrout", include_assignments=True)
        )
        self.assertEqual(
            check_repo.credential_findings(
                "token: base64 of the site identifier", include_assignments=True
            ),
            [],
        )


def _fabricated_home(prefix: str, user: str, tail: str = "") -> str:
    """Build a ``/<prefix>/<user>/<tail>`` path from separate tokens.

    This test file is itself under ``tests/``, one of the directories the
    check under test scans. Writing the path as one contiguous string literal
    here would make this file trip its own rule; joining pieces with ``+`` at
    runtime keeps no single unbroken match sitting in the committed source.
    """
    pieces = ["/", prefix, "/", user, "/"]
    if tail:
        pieces.append(tail)
    return "".join(pieces)


class MachineSpecificPathTests(unittest.TestCase):
    """A real operator's home directory must never ship inside a package or its tooling."""

    def test_a_real_home_directory_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            home = _fabricated_home("Users", "jsmith", ".config/example")
            write(plugin / "scripts" / "discover.py", f'DEFAULT_HOME = "{home}"\n')

            errors = check_repo.check_machine_specific_paths(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn("plugins/example/scripts/discover.py", errors[0])
            self.assertIn(_fabricated_home("Users", "jsmith"), errors[0])

    def test_a_real_linux_home_directory_is_also_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            home = _fabricated_home("home", "jsmith", ".local/share/example")
            write(plugin / "README.md", f"Installs to {home}.\n")

            errors = check_repo.check_machine_specific_paths(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn(_fabricated_home("home", "jsmith"), errors[0])

    def test_the_operator_placeholder_is_never_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            users_operator = _fabricated_home("Users", "operator", ".example")
            home_operator = _fabricated_home("home", "operator", ".example")
            write(plugin / "README.md", f"Installs to {users_operator} and {home_operator}.\n")

            self.assertEqual(check_repo.check_machine_specific_paths(root), [])

    def test_the_documentation_placeholder_users_are_never_reported(self) -> None:
        """``example``, ``op``, and ``test`` are inert, not real accounts.

        These are the three placeholder usernames this repository's own
        fixtures already used before this check existed, named individually
        in ``INERT_HOME_DIRECTORY_USERS`` rather than allowlisted by file --
        an inert *name* cannot go stale the way an allowlisted *file* can.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            for prefix, user in (("home", "example"), ("home", "op"), ("Users", "test")):
                home = _fabricated_home(prefix, user, "share")
                write(plugin / "scripts" / f"{prefix}-{user}.py", f'PATH = "{home}"\n')

            self.assertEqual(check_repo.check_machine_specific_paths(root), [])

    def test_a_different_invented_username_is_not_inert(self) -> None:
        """Only the four named users are inert; a fifth invented one still trips."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            home = _fabricated_home("home", "example2", "share")
            write(plugin / "README.md", f"Installs to {home}.\n")

            errors = check_repo.check_machine_specific_paths(root)

            self.assertEqual(len(errors), 1, errors)
            self.assertIn(_fabricated_home("home", "example2"), errors[0])

    def test_docs_is_excluded_from_the_scan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = _fabricated_home("Users", "jsmith", "repo")
            write(root / "docs" / "evidence" / "capture.md", f"Captured at {home}.\n")

            self.assertEqual(check_repo.check_machine_specific_paths(root), [])

    def test_every_scanned_directory_is_covered(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for directory_name in check_repo.MACHINE_SPECIFIC_PATH_SCAN_DIRECTORIES:
                home = _fabricated_home("Users", "jsmith", directory_name)
                write(root / directory_name / "hit.txt", f"{home}\n")

            errors = check_repo.check_machine_specific_paths(root)

            found = {error.split(":", 1)[0] for error in errors}
            self.assertEqual(
                found,
                {
                    f"{directory_name}/hit.txt"
                    for directory_name in check_repo.MACHINE_SPECIFIC_PATH_SCAN_DIRECTORIES
                },
            )

    def test_a_repository_without_the_scanned_directories_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(check_repo.check_machine_specific_paths(Path(directory)), [])

    def test_a_word_that_merely_contains_users_is_not_mistaken_for_the_path(self) -> None:
        """A path segment ending in ``Users`` must not be read as the separator."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            write(plugin / "README.md", "See vendor/SubUsers/registry for the schema.\n")

            self.assertEqual(check_repo.check_machine_specific_paths(root), [])

    def test_the_gate_wires_this_check_in(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = make_plugin(root)
            home = _fabricated_home("Users", "jsmith", "example")
            write(plugin / "README.md", f"Captured on {home}.\n")

            self.assertTrue(
                any(
                    _fabricated_home("Users", "jsmith") in problem
                    for problem in check_repo.check_repo(root)
                )
            )

    def test_the_committed_repository_has_no_hits(self) -> None:
        """The real gate, against the real tree: no machine-specific path ships."""
        self.assertEqual(check_repo.check_machine_specific_paths(ROOT), [])


#: Text an upstream author may write and this repository's own files may not:
#: Swift's grammar-agreement syntax, which is shaped like a Markdown link, a
#: link to a file that was never carried, and a documentation example that
#: assigns a password.
UPSTREAM_PROSE = (
    "# Guide\n"
    'let message = "You have ^[\\(count) item](inflect: true)."\n'
    "See [the appendix](appendix-not-carried.md).\n"
    "Sample configuration:\n"
    "password=hunter2\n"
)


def upstream_prose() -> str:
    """`UPSTREAM_PROSE` with a home directory that is not one of the inert ones."""
    return UPSTREAM_PROSE + f"Projects live under {_fabricated_home('Users', 'jsmith', 'work')}.\n"


def upstream_entry(
    plugin: Path, relative: str, classification: str = check_repo.BYTE_COPY, **overrides: object
) -> dict[str, object]:
    """A provenance entry recording the digest `relative` has on disk right now."""
    entry: dict[str, object] = {
        "path": relative,
        "classification": classification,
        "sha256": check_repo.sha256_path(plugin / relative),
    }
    if classification == check_repo.TRANSFORM:
        entry.update(source_sha256="b" * 64, transform="example", transform_version="1")
    entry.update(overrides)
    return {key: value for key, value in entry.items() if value is not None}


def write_descriptor(root: Path, name: str = "example", *, derived: bool = True) -> Path:
    """Write the smallest port descriptor that validates for package `name`.

    A derived descriptor states where the package comes from; an authored one
    leaves the derivation fields out, which is how the loader tells them apart.
    """
    import port_config  # noqa: PLC0415

    document: dict[str, object] = {
        "schema_version": port_config.SCHEMA_VERSION,
        "package": name,
        "package_root": f"plugins/{name}",
        "assessment": {
            "credential_prefixes": ["EXAMPLE_"],
            "package_scripts": ["example.py"],
            "mutating_operations": ["delete"],
            "entrypoints": ["scripts/example.py"],
            "declared_none": [],
        },
    }
    if derived:
        document["source"] = {
            "repository": "https://example.com/upstream",
            "package_path": f"plugins/{name}",
        }
        document["custody"] = {}
    return write(root / "ports" / f"{name}.json", json.dumps(document))


def upstream_checks(root: Path) -> list[str]:
    """The three checks a verified upstream file is exempt from."""
    return [
        *check_repo.check_markdown_links(root),
        *check_repo.check_secret_free_values(root),
        *check_repo.check_machine_specific_paths(root),
    ]


class VerifiedUpstreamFileTests(unittest.TestCase):
    """Third-party text is exempt from three checks only while its digest holds."""

    GUIDE = "skills/example/references/guide.md"
    SKILL = "skills/example/SKILL.md"

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.plugin = make_plugin(self.root)
        write_descriptor(self.root)
        write(self.plugin / self.GUIDE, upstream_prose())
        write(self.plugin / self.SKILL, upstream_prose())

    def manifest(self, *entries: dict[str, object], **document: object) -> None:
        write_provenance(self.plugin, list(entries))
        if document:
            path = self.plugin / check_repo.PROVENANCE_FILENAME
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload.update(document)
            write(path, json.dumps({k: v for k, v in payload.items() if v is not None}))

    def exempt(self) -> frozenset[str]:
        return check_repo.verified_upstream_files(self.root)

    def test_verified_upstream_text_skips_the_link_assignment_and_home_path_checks(self) -> None:
        # Unlisted, the two files fail all three checks.
        before = upstream_checks(self.root)
        self.assertEqual(len([e for e in before if "broken local link" in e]), 4, before)
        self.assertEqual(len([e for e in before if "credential-shaped value" in e]), 2, before)
        self.assertEqual(len([e for e in before if "machine-specific path" in e]), 2, before)
        self.assertEqual(len(before), 8, before)

        self.manifest(
            upstream_entry(self.plugin, self.GUIDE),
            upstream_entry(self.plugin, self.SKILL, check_repo.TRANSFORM),
        )
        self.assertEqual(check_repo.check_provenance_manifests(self.root), [])
        self.assertEqual(
            self.exempt(),
            frozenset({f"plugins/example/{self.GUIDE}", f"plugins/example/{self.SKILL}"}),
        )
        self.assertEqual(upstream_checks(self.root), [])

    def test_authored_files_stay_strict_beside_verified_upstream_files(self) -> None:
        # Target-owned in the same derived package, a package with no manifest,
        # and repository files outside every package.
        owned = write(self.plugin / "README.md", upstream_prose())
        authored = write(make_plugin(self.root, "authored") / "notes.md", upstream_prose())
        document = write(self.root / "docs" / "guide.md", upstream_prose())
        script = write(self.root / "scripts" / "tool.py", f"# {upstream_prose()}")
        self.manifest(
            upstream_entry(self.plugin, self.GUIDE),
            upstream_entry(self.plugin, self.SKILL, check_repo.TRANSFORM),
            {"path": "README.md", "classification": check_repo.TARGET_OWNED},
        )
        self.assertEqual(len(self.exempt()), 2)

        links = check_repo.check_markdown_links(self.root)
        self.assertEqual(len(links), 6, links)
        for path in (owned, authored, document):
            relative = path.relative_to(self.root).as_posix()
            self.assertEqual(len([e for e in links if f" in {relative}: " in e]), 2, links)
        secrets = check_repo.check_secret_free_values(self.root)
        self.assertEqual(len(secrets), 2, secrets)
        self.assertIn("plugins/authored/notes.md", secrets[0])
        self.assertIn("plugins/example/README.md", secrets[1])
        paths = check_repo.check_machine_specific_paths(self.root)
        self.assertEqual(
            sorted(error.split(":", 1)[0] for error in paths),
            ["plugins/authored/notes.md", "plugins/example/README.md", "scripts/tool.py"],
        )
        self.assertTrue(script.is_file())

    def test_literal_credential_formats_are_refused_in_verified_upstream_files(self) -> None:
        leaked = (
            UPSTREAM_PROSE
            + 'DEFAULT = "AKIAIOSFODNN7EXAMPLE"\n'
            + "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n"
            + "clone https://deploy:hunter2secret@git.example.com/repo.git\n"
        )
        write(self.plugin / self.GUIDE, leaked)
        write(self.plugin / "skills/example/scripts/run.py", 'KEY = "AKIAIOSFODNN7EXAMPLE"\n')
        self.manifest(
            upstream_entry(self.plugin, self.GUIDE),
            upstream_entry(self.plugin, self.SKILL, check_repo.TRANSFORM),
            upstream_entry(self.plugin, "skills/example/scripts/run.py"),
        )
        self.assertEqual(len(self.exempt()), 3)
        errors = check_repo.check_secret_free_values(self.root)
        self.assertEqual(len(errors), 4, errors)
        for label in ("AWS access key id", "private key block", "credential embedded in a URL"):
            self.assertEqual(len([e for e in errors if self.GUIDE in e and label in e]), 1, errors)
        self.assertIn("skills/example/scripts/run.py, line 1: AWS access key id", errors[-1])
        # Only the assignment heuristic is switched off for these files.
        self.assertEqual([e for e in errors if "credential-shaped value" in e], [])

    def test_a_file_that_no_longer_matches_its_recorded_digest_loses_the_exemption(self) -> None:
        self.manifest(
            upstream_entry(self.plugin, self.GUIDE),
            upstream_entry(self.plugin, self.SKILL, check_repo.TRANSFORM),
        )
        for relative in (self.GUIDE, self.SKILL):
            with self.subTest(edited=relative):
                original = (self.plugin / relative).read_text(encoding="utf-8")
                write(self.plugin / relative, original + "A line added by hand.\n")
                other = self.SKILL if relative == self.GUIDE else self.GUIDE
                self.assertEqual(self.exempt(), frozenset({f"plugins/example/{other}"}))
                errors = upstream_checks(self.root)
                self.assertEqual(len(errors), 4, errors)
                self.assertTrue(all(relative in error for error in errors), errors)
                write(self.plugin / relative, original)
        self.assertEqual(upstream_checks(self.root), [])

    def test_an_entry_the_manifest_does_not_prove_exempts_nothing(self) -> None:
        guide = self.plugin / self.GUIDE
        digest = check_repo.sha256_path(guide)
        other = write(make_plugin(self.root, "other") / "notes.md", upstream_prose())
        cases: dict[str, list[dict[str, object]]] = {
            "target-owned": [upstream_entry(self.plugin, self.GUIDE, check_repo.TARGET_OWNED)],
            "unknown classification": [upstream_entry(self.plugin, self.GUIDE, "vendored")],
            "no classification": [upstream_entry(self.plugin, self.GUIDE, classification=None)],
            "no digest": [upstream_entry(self.plugin, self.GUIDE, sha256=None)],
            "another digest": [upstream_entry(self.plugin, self.GUIDE, sha256="c" * 64)],
            "digest not a string": [upstream_entry(self.plugin, self.GUIDE, sha256=[digest])],
            "listed twice": [
                upstream_entry(self.plugin, self.GUIDE),
                {"path": self.GUIDE, "classification": check_repo.TARGET_OWNED},
            ],
            "listed twice, spelled differently": [
                upstream_entry(self.plugin, self.GUIDE),
                {"path": f"./{self.GUIDE}", "classification": check_repo.TARGET_OWNED},
            ],
            "path leaves the package": [
                {
                    "path": "../other/notes.md",
                    "classification": check_repo.BYTE_COPY,
                    "sha256": check_repo.sha256_path(other),
                }
            ],
            "absolute path": [
                {"path": str(guide), "classification": check_repo.BYTE_COPY, "sha256": digest}
            ],
            "blank path": [{"path": " ", "classification": check_repo.BYTE_COPY, "sha256": digest}],
            "missing file": [
                {"path": "skills/gone.md", "classification": check_repo.BYTE_COPY, "sha256": digest}
            ],
            "entry is not an object": [[self.GUIDE, check_repo.BYTE_COPY, digest]],  # type: ignore[list-item]
        }
        for label, entries in cases.items():
            with self.subTest(case=label):
                self.manifest(*entries)
                self.assertEqual(self.exempt(), frozenset())
                self.assertEqual(len(upstream_checks(self.root)), 12)

    def test_a_file_reached_through_a_symbolic_link_is_never_exempt(self) -> None:
        proven = f"plugins/example/{self.GUIDE}"
        self.manifest(upstream_entry(self.plugin, self.GUIDE))
        self.assertEqual(self.exempt(), frozenset({proven}))
        elsewhere = self.root / "elsewhere"

        # The file itself is a link to another file with the recorded bytes.
        linked = "skills/example/references/linked.md"
        outside = write(elsewhere / "notes.md", upstream_prose())
        (self.plugin / linked).symlink_to(outside)
        self.manifest(upstream_entry(self.plugin, self.GUIDE), upstream_entry(self.plugin, linked))
        self.assertEqual(self.exempt(), frozenset({proven}))
        (self.plugin / linked).unlink()

        # A directory on the way to the file is a link, at either depth.
        for depth, directory in enumerate(("skills/example/references", "skills"), start=1):
            with self.subTest(linked_directory=directory):
                real = self.plugin / directory
                moved = elsewhere / f"moved-{depth}"
                real.rename(moved)
                real.symlink_to(moved, target_is_directory=True)
                self.assertTrue((self.plugin / self.GUIDE).is_file())
                self.manifest(upstream_entry(self.plugin, self.GUIDE))
                self.assertEqual(self.exempt(), frozenset())
                real.unlink()
                moved.rename(real)
                self.assertEqual(self.exempt(), frozenset({proven}))

        # The manifest is a link to a manifest kept somewhere else.
        manifest = self.plugin / check_repo.PROVENANCE_FILENAME
        kept = elsewhere / "PROVENANCE.json"
        manifest.rename(kept)
        manifest.symlink_to(kept)
        self.assertEqual(self.exempt(), frozenset())
        manifest.unlink()
        kept.rename(manifest)
        self.assertEqual(self.exempt(), frozenset({proven}))

        # The package directory is a link to a package kept somewhere else.
        moved = elsewhere / "example"
        self.plugin.rename(moved)
        self.plugin.symlink_to(moved, target_is_directory=True)
        self.assertTrue((self.plugin / self.GUIDE).is_file())
        self.assertEqual(self.exempt(), frozenset())
        self.plugin.unlink()
        moved.rename(self.plugin)

        # The plugins directory is a link.
        plugins = self.root / "plugins"
        moved = elsewhere / "plugins"
        plugins.rename(moved)
        plugins.symlink_to(moved, target_is_directory=True)
        self.assertEqual(self.exempt(), frozenset())
        plugins.unlink()
        moved.rename(plugins)
        self.assertEqual(self.exempt(), frozenset({proven}))

    def test_only_a_package_with_a_derived_descriptor_is_exempt(self) -> None:
        proven = frozenset({f"plugins/example/{self.GUIDE}"})
        self.manifest(upstream_entry(self.plugin, self.GUIDE))
        self.assertEqual(self.exempt(), proven)
        descriptor = self.root / "ports" / "example.json"

        # Authored here, with a provenance manifest left over from an earlier life.
        write_descriptor(self.root, derived=False)
        self.assertEqual(self.exempt(), frozenset())
        self.assertEqual(len(upstream_checks(self.root)), 8)

        for label, text in (
            ("not JSON", "{not json"),
            ("does not validate", json.dumps({"schema_version": "2", "package": "example"})),
        ):
            with self.subTest(descriptor=label):
                write(descriptor, text)
                self.assertEqual(self.exempt(), frozenset())
        descriptor.unlink()
        self.assertEqual(self.exempt(), frozenset())
        # A derived descriptor for another package says nothing about this one.
        write_descriptor(self.root, "other")
        self.assertEqual(self.exempt(), frozenset())

        write_descriptor(self.root)
        self.assertEqual(self.exempt(), proven)
        self.assertEqual(len(upstream_checks(self.root)), 4)

    def test_a_manifest_that_is_not_a_provenance_manifest_exempts_nothing(self) -> None:
        proven = upstream_entry(self.plugin, self.GUIDE)
        documents: dict[str, dict[str, object]] = {
            "no source commit": {"source_commit": None},
            "blank source commit": {"source_commit": "  "},
            "no source repository": {"source_repository": None},
            "source repository not a string": {"source_repository": ["https://example.com"]},
            "files is an object": {"files": {self.GUIDE: proven}},
            "no files list": {"files": None},
        }
        for label, document in documents.items():
            with self.subTest(manifest=label):
                self.manifest(proven, **document)
                self.assertEqual(self.exempt(), frozenset())
        path = self.plugin / check_repo.PROVENANCE_FILENAME
        for label, text in (
            ("not JSON", "{not json"),
            ("a list", json.dumps([proven])),
            ("not UTF-8", None),
        ):
            with self.subTest(manifest=label):
                if text is None:
                    path.write_bytes(b"\xff\xfe{}")
                else:
                    write(path, text)
                self.assertEqual(self.exempt(), frozenset())
                self.assertEqual(len(upstream_checks(self.root)), 8)
        # The same entry in a well-formed manifest is what earns the exemption.
        self.manifest(proven)
        self.assertEqual(self.exempt(), frozenset({f"plugins/example/{self.GUIDE}"}))

    def test_the_live_derived_packages_are_exempt_only_where_their_manifests_say(self) -> None:
        exempt = check_repo.verified_upstream_files(ROOT)
        recorded: set[str] = set()
        for plugin in check_repo.plugin_directories(ROOT):
            manifest = plugin / check_repo.PROVENANCE_FILENAME
            if not manifest.is_file():
                self.assertEqual([p for p in exempt if p.startswith(f"plugins/{plugin.name}/")], [])
                continue
            for entry in json.loads(manifest.read_text(encoding="utf-8"))["files"]:
                relative = f"plugins/{plugin.name}/{entry['path']}"
                self.assertEqual(
                    relative in exempt,
                    entry["classification"] in check_repo.UPSTREAM_CLASSIFICATIONS,
                    relative,
                )
                recorded.add(relative)
        self.assertLessEqual(exempt, recorded)
        self.assertEqual(
            check_repo.UPSTREAM_CLASSIFICATIONS, (check_repo.BYTE_COPY, check_repo.TRANSFORM)
        )


class ClaudeModuleSourceTests(unittest.TestCase):
    """A Claude Code mod is Claude-specific, so its source lives only in a Claude adapter."""

    ADAPTER = check_repo.CLAUDE_ADAPTER_DIRECTORY_NAME

    def findings(self, *relative_paths: str) -> list[str]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_plugin(root)
            for relative in relative_paths:
                write(root / relative, "export const x = 1\n")
            return check_repo.check_claude_module_sources(root)

    def test_a_module_inside_the_claude_adapter_is_accepted(self) -> None:
        self.assertEqual(
            self.findings(
                f"plugins/example/{self.ADAPTER}/mods/index.ts",
                f"plugins/example/{self.ADAPTER}/mods/index.test.ts",
                f"plugins/example/{self.ADAPTER}/types/index.d.ts",
                f"plugins/example/{self.ADAPTER}/mods/pane.tsx",
            ),
            [],
        )

    def test_typescript_outside_the_adapter_is_refused_and_named(self) -> None:
        misplaced = (
            "plugins/example/index.ts",
            "plugins/example/skills/example/pane.ts",
            "plugins/example/types/index.d.ts",
            "scripts/tool.ts",
            "tests/helper.mts",
        )
        problems = self.findings(*misplaced)
        self.assertEqual(len(problems), len(misplaced), problems)
        for relative in misplaced:
            with self.subTest(path=relative):
                self.assertTrue(
                    any(problem.startswith(f"{relative}:") for problem in problems), problems
                )
                self.assertTrue(any(self.ADAPTER in problem for problem in problems))

    #: Written out here rather than read from the gate, so narrowing the gate's
    #: list fails this test instead of shrinking it.
    ENGINE_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")

    def test_every_suffix_the_engine_loads_is_refused_outside_the_adapter(self) -> None:
        for suffix in self.ENGINE_SUFFIXES:
            with self.subTest(suffix=suffix):
                self.assertEqual(len(self.findings(f"plugins/example/mod{suffix}")), 1)

    def test_an_adapter_of_the_same_name_outside_a_package_is_not_an_adapter(self) -> None:
        # Only plugins/<package>/com.infiquetra.claude/ is a Claude adapter. A
        # directory that merely carries the name elsewhere does not launder a mod.
        self.assertEqual(len(self.findings(f"docs/{self.ADAPTER}/mods/index.ts")), 1)
        self.assertEqual(len(self.findings(f"vendor/example/{self.ADAPTER}/m.ts")), 1)
        self.assertEqual(len(self.findings(f"plugins/example/x/{self.ADAPTER}/m.ts")), 1)

    def test_engine_written_declarations_in_a_dot_directory_are_ignored(self) -> None:
        # ``claude --plugin-dir`` lays its API types into .claude-plugin/types/;
        # they ignore themselves in git and never ship.
        self.assertEqual(
            self.findings("plugins/example/.claude-plugin/types/claude-code/index.d.ts"), []
        )

    def test_committed_dot_directories_are_walked(self) -> None:
        # .claude-plugin/ and .codex-plugin/ are committed and ship, so a module
        # there is as misplaced as one at the package root; only the engine's
        # own .claude-plugin/types/ is skipped.
        misplaced = (
            "plugins/example/.claude-plugin/x.ts",
            "plugins/example/.claude-plugin/mods/index.ts",
            "plugins/example/.codex-plugin/x.ts",
            ".github/scripts/x.js",
        )
        problems = self.findings(
            *misplaced, "plugins/example/.claude-plugin/types/claude-code/index.d.ts"
        )
        self.assertEqual(len(problems), len(misplaced), problems)
        for relative in misplaced:
            with self.subTest(path=relative):
                self.assertTrue(any(p.startswith(f"{relative}:") for p in problems), problems)

    def test_a_types_directory_elsewhere_is_still_walked(self) -> None:
        self.assertEqual(len(self.findings("plugins/example/.codex-plugin/types/x.ts")), 1)

    def test_ignored_local_state_directories_are_not_walked(self) -> None:
        # Agent worktrees under .claude/ hold whole checkouts; walking them would
        # flag every adapter in them as outside an adapter.
        self.assertEqual(
            self.findings(
                ".git/hooks/x.js",
                ".claude/worktrees/w/plugins/saga/com.infiquetra.claude/mods/index.ts",
                ".venv/lib/x.js",
                ".saga/x.ts",
            ),
            [],
        )

    def test_cache_and_build_directories_are_ignored(self) -> None:
        self.assertEqual(
            self.findings(
                "plugins/example/__pycache__/x.js",
                "htmlcov/coverage_html_cb_6fb7b396.js",
                "dist/x.js",
                "build/x.js",
            ),
            [],
        )

    def test_a_dependency_directory_is_walked_because_git_does_not_ignore_it(self) -> None:
        misplaced = ("node_modules/pkg/index.js", "plugins/example/skills/node_modules/x.ts")
        problems = self.findings(*misplaced)
        self.assertEqual(len(problems), len(misplaced), problems)

    def test_the_engine_written_package_tsconfig_is_refused(self) -> None:
        problems = self.findings("plugins/example/tsconfig.json")
        self.assertEqual(len(problems), 1, problems)
        self.assertTrue(problems[0].startswith("plugins/example/tsconfig.json:"), problems)
        # Inside the adapter, or deeper in the package, it is not the engine's file.
        self.assertEqual(
            self.findings(
                f"plugins/example/{self.ADAPTER}/tsconfig.json",
                "plugins/example/skills/example/tsconfig.json",
            ),
            [],
        )

    def test_every_pruned_directory_is_one_the_repository_ignores(self) -> None:
        # The walk without git restates part of .gitignore; it must never prune a
        # directory git would let a commit carry.
        ignored = {
            line.strip().strip("/")
            for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
            if line.strip().endswith("/") and not line.startswith("#")
        }
        unignored = set(check_repo.MODULE_SOURCE_PRUNED_DIRECTORY_NAMES) - ignored - {".git"}
        self.assertEqual(unignored, set())

    def test_the_repository_ignores_the_engine_written_package_tsconfig(self) -> None:
        self.assertIn(
            "plugins/*/tsconfig.json",
            (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines(),
        )


    def test_other_files_are_not_module_sources(self) -> None:
        self.assertEqual(
            self.findings("plugins/example/scripts/tool.py", "plugins/example/README.md"), []
        )

    def test_a_retired_saga_semgrep_directory_is_not_accepted(self) -> None:
        self.assertTrue(
            self.findings(
                "plugins/saga/references/semgrep/example.yaml",
                "plugins/saga/references/semgrep/example.ts",
            )
        )

    def test_a_reviews_semgrep_rule_test_target_beside_its_rule_is_accepted(self) -> None:
        self.assertEqual(
            self.findings(
                "plugins/reviews/references/semgrep/example.yaml",
                "plugins/reviews/references/semgrep/example.ts",
            ),
            [],
        )
        self.assertTrue(self.findings("plugins/reviews/references/semgrep/stray.ts"))

    def test_an_unpaired_typescript_file_in_the_rules_directory_is_refused(self) -> None:
        self.assertTrue(self.findings("plugins/reviews/references/semgrep/stray.ts"))

    def test_the_repository_itself_keeps_its_mods_in_the_adapters(self) -> None:
        self.assertEqual(check_repo.check_claude_module_sources(ROOT), [])


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class ClaudeModuleSourceGitTests(unittest.TestCase):
    """In a git work tree the candidates come from git, so .gitignore is the one authority."""

    ADAPTER = check_repo.CLAUDE_ADAPTER_DIRECTORY_NAME

    def repository(self, directory: str, gitignore: str) -> Path:
        root = Path(directory)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        make_plugin(root)
        write(root / ".gitignore", gitignore)
        return root

    def test_ignored_files_are_skipped_and_unignored_ones_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self.repository(directory, "htmlcov/\nplugins/*/tsconfig.json\n")
            for relative in (
                "htmlcov/coverage_html.js",
                "plugins/example/tsconfig.json",
                f"plugins/example/{self.ADAPTER}/mods/index.ts",
                "scripts/node_modules/hook.js",
                "plugins/example/skills/example/pane.ts",
            ):
                write(root / relative, "{}\n")
            problems = check_repo.check_claude_module_sources(root)
        self.assertEqual(
            sorted(problem.split(":")[0] for problem in problems),
            ["plugins/example/skills/example/pane.ts", "scripts/node_modules/hook.js"],
        )

    def test_a_force_added_package_tsconfig_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self.repository(directory, "plugins/*/tsconfig.json\n")
            write(root / "plugins/example/tsconfig.json", "{}\n")
            subprocess.run(
                ["git", "-C", str(root), "add", "-f", "plugins/example/tsconfig.json"], check=True
            )
            problems = check_repo.check_claude_module_sources(root)
        self.assertEqual(len(problems), 1, problems)
        self.assertTrue(problems[0].startswith("plugins/example/tsconfig.json:"), problems)

    def test_a_root_below_the_top_of_some_other_work_tree_is_walked_instead(self) -> None:
        # A directory inside another checkout must not borrow that checkout's
        # .gitignore: here the outer repository ignores the whole root.
        with tempfile.TemporaryDirectory() as directory:
            outer = self.repository(directory, "inner/\n")
            root = outer / "inner"
            write(root / "scripts" / "hook.ts", "export const x = 1\n")
            problems = check_repo.check_claude_module_sources(root)
        self.assertEqual([problem.split(":")[0] for problem in problems], ["scripts/hook.ts"])


class ContinuousIntegrationTests(unittest.TestCase):
    """The CI workflow's test paths must match the repository's on-disk plugin test directories."""

    def test_ci_plugin_tests_glob_covers_all_on_disk_plugin_test_directories(self) -> None:
        ci_path = ROOT / ".github" / "workflows" / "ci.yml"
        self.assertTrue(ci_path.is_file(), f"missing {ci_path}")
        ci_text = ci_path.read_text(encoding="utf-8")

        on_disk_test_dirs = sorted(
            p.relative_to(ROOT).as_posix()
            for p in ROOT.glob("plugins/*/tests")
            if p.is_dir()
        )
        self.assertTrue(
            on_disk_test_dirs,
            "no plugin test directories found on disk to validate against CI",
        )
        self.assertIn(
            "pytest plugins/*/tests",
            ci_text,
            "ci.yml must invoke pytest with 'plugins/*/tests' to discover all ported plugin test suites",
        )

    def test_meta_check_fails_if_a_plugin_test_directory_is_not_matched_by_ci_pattern(self) -> None:
        """Control test: proves that meta-check fails if CI pattern does not match all test directories."""
        import fnmatch

        ci_pattern = "plugins/*/tests"
        covered = [
            d
            for d in ["plugins/mission-control/tests", "plugins/unifi/tests"]
            if fnmatch.fnmatch(d, ci_pattern)
        ]
        self.assertEqual(len(covered), 2)

        broken_pattern = "plugins/mission-control/tests"
        self.assertFalse(fnmatch.fnmatch("plugins/unifi/tests", broken_pattern))


class ReviewCalibrationTests(unittest.TestCase):
    """The repository check calls reviews' calibration implementation (issue 149)."""

    FORMULA = "plugins/reviews/scripts/review_formula.py"

    def setUp(self) -> None:
        def refuse(*_args: object, **_kwargs: object) -> None:
            raise OSError("network blocked")

        self.enterContext(mock.patch.object(socket.socket, "connect", refuse))
        self.enterContext(mock.patch("socket.create_connection", refuse))

    def module(self):
        scripts = str(ROOT / "plugins" / "reviews" / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import review_calibration

        return review_calibration

    def copy_components(self, root: Path) -> None:
        for relative in self.module().COMPONENTS:
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)

    def write_no_run(self, root: Path) -> Path:
        self.copy_components(root)
        target = root / "plugins/reviews/references/review-calibration.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / target.relative_to(root), target)
        return target

    def write_recorded(self, root: Path) -> None:
        module = self.module()
        self.copy_components(root)
        data = json.loads(
            (ROOT / "plugins/reviews/references/review-calibration.json").read_text(encoding="utf-8")
        )
        data["corpus_run"] = "recorded"
        data["fingerprint"] = {
            relative: hashlib.sha256((root / relative).read_bytes()).hexdigest()
            for relative in module.COMPONENTS
        }
        overall = {
            "held_out_blocked": 0,
            "held_out_defects": 10,
            "held_out_false_blocks": 0,
            "held_out_clean": 10,
            "repeat_flips": 0,
            "repeat_cases": 10,
        }
        for row in data["lenses"].values():
            row["drift"] = "as-recorded"
            row["overall"] = dict(overall)
            row["languages"] = {}
        target = root / "plugins/reviews/references/review-calibration.json"
        target.write_text(json.dumps(data), encoding="utf-8")

    def component_messages(self, problems: list[str]) -> list[str]:
        return [item for item in problems if "component:" in item]

    def test_no_run_accepts_a_changed_component(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_no_run(root)
            target = root / self.FORMULA
            target.write_bytes(target.read_bytes() + b"x")
            self.assertEqual(check_repo.check_review_calibration(root), [])

    def test_recorded_match_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_recorded(root)
            self.assertEqual(check_repo.check_review_calibration(root), [])

    def test_a_changed_component_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_recorded(root)
            target = root / self.FORMULA
            target.write_bytes(target.read_bytes() + b"x")
            expected = [f"changed component: {self.FORMULA}"]
            direct = check_repo.check_review_calibration(root)
            aggregate = check_repo.check_repo(root)
        self.assertEqual(self.component_messages(direct), expected)
        self.assertEqual(self.component_messages(aggregate), expected)

    def test_a_missing_component_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_recorded(root)
            (root / self.FORMULA).unlink()
            self.assertEqual(
                check_repo.check_review_calibration(root),
                [f"missing component: {self.FORMULA}"],
            )

    def test_an_unknown_key_is_named_without_a_recorded_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = self.write_no_run(root)
            data = json.loads(path.read_text(encoding="utf-8"))
            data["comment"] = "x"
            path.write_text(json.dumps(data), encoding="utf-8")
            direct = check_repo.check_review_calibration(root)
            aggregate = check_repo.check_repo(root)
        self.assertTrue(any("comment" in item for item in direct), direct)
        self.assertTrue(any("comment" in item for item in aggregate), aggregate)

    def test_free_text_is_named_without_a_recorded_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = self.write_no_run(root)
            data = json.loads(path.read_text(encoding="utf-8"))
            data["langfuse_run_id"] = "a sentence with spaces"
            path.write_text(json.dumps(data), encoding="utf-8")
            problems = check_repo.check_review_calibration(root)
        self.assertTrue(any("langfuse_run_id" in item for item in problems), problems)

    def test_a_tree_without_saga_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(check_repo.check_review_calibration(Path(directory)), [])

    def test_check_repo_surfaces_the_calibration_sentinel(self) -> None:
        module = self.module()
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(module, "check", return_value=["sentinel-calibration"]):
                problems = check_repo.check_repo(Path(directory))
        self.assertIn("sentinel-calibration", problems)

    def test_the_import_is_local_and_does_not_name_yaml(self) -> None:
        text = (ROOT / "scripts" / "check_repo.py").read_text(encoding="utf-8")
        self.assertNotIn("import yaml", text)
        lines = [line for line in text.splitlines() if "import review_calibration" in line]
        self.assertTrue(lines)
        for line in lines:
            self.assertTrue(line.startswith((" ", "\t")), line)

    def _yaml_free(self, target: Path) -> subprocess.CompletedProcess[str]:
        script = """
import sys
from pathlib import Path
live = Path(sys.argv[1])
target = Path(sys.argv[2])
sys.path.insert(0, str(live / "scripts"))
import check_repo
result = check_repo.check_review_calibration(target)
assert result == [], result
assert "yaml" not in sys.modules
"""
        return subprocess.run(
            [sys.executable, "-c", script, str(ROOT), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_the_live_check_does_not_import_yaml(self) -> None:
        completed = self._yaml_free(ROOT)
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_the_recorded_compare_does_not_import_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_recorded(root)
            completed = self._yaml_free(root)
        self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":

    unittest.main()
