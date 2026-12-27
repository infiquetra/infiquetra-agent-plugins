"""Unit tests for scripts/clean_broken_skill_symlinks.py (issue #437).

Uses unittest.TestCase and tempfile.TemporaryDirectory so scripts/ci/run_root_tests.py
discovers and runs every case without pytest.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import clean_broken_skill_symlinks as cleaner  # noqa: E402
import install_client  # noqa: E402


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _write_git_origin(root: Path, url: str) -> None:
    git = root / ".git"
    git.mkdir(parents=True, exist_ok=True)
    (git / "config").write_text(f'[remote "origin"]\n\turl = {url}\n', encoding="utf-8")


class CleanBrokenSkillSymlinksTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.home = self.base / "home"
        self.home.mkdir()
        self.catalog = self.base / "catalog"
        self._seed_catalog(self.catalog)

    def _seed_catalog(self, catalog: Path) -> None:
        plan_skill = catalog / "plugins" / "plan" / "skills" / "plan"
        plan_skill.mkdir(parents=True)
        (plan_skill / "SKILL.md").write_text("---\nname: plan\ndescription: plan\n---\n", encoding="utf-8")
        _write_json(
            catalog / "plugins" / "plan" / "plugin.json",
            {"name": "plan", "version": "0.2.1", "description": "plan"},
        )
        hook_script = catalog / "plugins" / "plan" / "com.infiquetra.codex" / "hooks" / "validate.py"
        hook_script.parent.mkdir(parents=True)
        hook_script.write_text("print('ok')\n", encoding="utf-8")
        _write_json(
            catalog / "plugins" / "plan" / "com.infiquetra.codex" / "hooks" / "hooks.json",
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Write",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": 'python3 "${CLAUDE_PLUGIN_ROOT}/com.infiquetra.codex/hooks/validate.py"',
                                    "timeout": 10,
                                }
                            ],
                        }
                    ]
                }
            },
        )
        _write_json(
            catalog / ".agents" / "plugins" / "marketplace.json",
            {
                "name": "infiquetra-agent-plugins",
                "plugins": [{"name": "plan", "source": {"source": "local", "path": "./plugins/plan"}}],
            },
        )

    def _seed_authoritative_codex_plan(self, catalog: Path | None = None) -> None:
        target_catalog = (catalog or self.catalog).resolve()
        codex_dir = self.home / ".codex"
        codex_dir.mkdir(parents=True, exist_ok=True)
        (codex_dir / "config.toml").write_text(
            '[marketplaces."infiquetra-agent-plugins"]\n'
            f'source = "{target_catalog}"\n\n'
            '[plugins."plan@infiquetra-agent-plugins"]\n'
            "enabled = true\n",
            encoding="utf-8",
        )
        hook_script = (
            target_catalog / "plugins" / "plan" / "com.infiquetra.codex" / "hooks" / "validate.py"
        ).resolve()
        _write_json(
            codex_dir / "hooks.json",
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Write",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f'python3 "{hook_script}"',
                                    "timeout": 10,
                                }
                            ],
                        }
                    ]
                }
            },
        )

    def _invoke(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cleaner.main(["--home", str(self.home), "--catalog", str(self.catalog), *args])
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_mutates_nothing_and_apply_plus_restore_reverses_all_three_classes(self) -> None:
        # Class 1: Antigravity dangling symlinks (catalog + legacy)
        gemini_skills = self.home / ".gemini" / "skills"
        gemini_skills.mkdir(parents=True)
        dangling_catalog = gemini_skills / "work"
        dangling_catalog_target = str(self.catalog / "plugins" / "saga" / "skills" / "work")
        os.symlink(dangling_catalog_target, dangling_catalog)

        legacy_root = self.base / "legacy-claude"
        _write_git_origin(legacy_root, "https://github.com/infiquetra/infiquetra-claude-plugins.git")
        dangling_legacy = gemini_skills / "qa"
        dangling_legacy_target = str(legacy_root / "plugins" / "saga" / "skills" / "qa")
        os.symlink(dangling_legacy_target, dangling_legacy)

        # Protected Antigravity plan link even when dangling into retired saga
        protected_gemini_plan = gemini_skills / "plan"
        os.symlink(str(self.catalog / "plugins" / "saga" / "skills" / "plan"), protected_gemini_plan)

        # Class 2: Claude disabled @synced across ALL 8 RETIRED_PACKAGES
        self.assertEqual(len(install_client.RETIRED_PACKAGES), 8)
        claude_settings = self.home / ".claude" / "settings.json"
        enabled_plugins = {f"{pkg}@synced": False for pkg in install_client.RETIRED_PACKAGES}
        enabled_plugins["reviews@infiquetra-agent-plugins"] = True
        enabled_plugins["active@synced"] = True
        enabled_plugins["unowned@synced"] = False
        _write_json(
            claude_settings,
            {"theme": "dark", "enabledPlugins": enabled_plugins},
        )
        _write_json(
            self.home / ".claude" / "plugins" / "known_marketplaces.json",
            {
                "infiquetra-agent-plugins": {
                    "source": {"source": "github", "repo": install_client.CATALOG_SLUG}
                }
            },
        )
        # Preserve ~/.claude/skills/synced/ (anthropic-skills)
        anthropic_skill = self.home / ".claude" / "skills" / "synced" / "pdf" / "SKILL.md"
        anthropic_skill.parent.mkdir(parents=True)
        anthropic_skill.write_text("pdf\n", encoding="utf-8")

        # Class 3: Authoritative Codex plan + duplicate ~/.agents/skills/plan & ~/.codex/skills/plan
        self._seed_authoritative_codex_plan()
        catalog_plan_skill = str(self.catalog / "plugins" / "plan" / "skills" / "plan")
        agents_plan = self.home / ".agents" / "skills" / "plan"
        agents_plan.parent.mkdir(parents=True)
        os.symlink(catalog_plan_skill, agents_plan)
        codex_plan = self.home / ".codex" / "skills" / "plan"
        codex_plan.parent.mkdir(parents=True)
        os.symlink(catalog_plan_skill, codex_plan)

        # Other client's plan link (~/.claude/skills/plan) MUST stay untouched
        claude_plan = self.home / ".claude" / "skills" / "plan"
        claude_plan.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(catalog_plan_skill, claude_plan)

        # Dry-run mutates nothing
        code, out, err = self._invoke("--dry-run", "--json")
        self.assertEqual(code, 0, err)
        preview = json.loads(out)
        self.assertEqual(preview["counts"]["antigravity_dangling"], 2)
        self.assertEqual(preview["counts"]["claude_disabled_synced"], 8)
        self.assertEqual(preview["counts"]["codex_duplicate_plan"], 2)
        self.assertTrue(os.path.islink(dangling_catalog))
        self.assertTrue(os.path.islink(dangling_legacy))
        self.assertTrue(os.path.islink(agents_plan))
        self.assertTrue(os.path.islink(codex_plan))
        self.assertEqual(len(json.loads(claude_settings.read_text())["enabledPlugins"]), 11)

        # Apply writes receipt and cleans ONLY the 3 proven classes
        receipt = self.base / "receipt.json"
        code, out, err = self._invoke("--apply", "--receipt", str(receipt), "--json")
        self.assertEqual(code, 0, err)
        self.assertTrue(receipt.is_file())
        self.assertFalse(os.path.lexists(dangling_catalog))
        self.assertFalse(os.path.lexists(dangling_legacy))
        self.assertFalse(os.path.lexists(agents_plan))
        self.assertFalse(os.path.lexists(codex_plan))

        # Preserved items stayed untouched
        self.assertTrue(os.path.islink(protected_gemini_plan))
        self.assertTrue(os.path.islink(claude_plan))
        self.assertEqual(anthropic_skill.read_text(encoding="utf-8"), "pdf\n")
        after_apply = json.loads(claude_settings.read_text(encoding="utf-8"))
        self.assertEqual(after_apply["theme"], "dark")
        self.assertEqual(
            after_apply["enabledPlugins"],
            {
                "reviews@infiquetra-agent-plugins": True,
                "active@synced": True,
                "unowned@synced": False,
            },
        )

        # Simulate subsequent user edits before restore: must NOT be clobbered!
        after_apply["userAddedSetting"] = "keep-me"
        after_apply["enabledPlugins"]["brand-new@official"] = True
        _write_json(claude_settings, after_apply)

        # Restore reverses BOTH dangling symlinks (islink/readlink) and Claude enabledPlugins
        code, out, err = self._invoke("--restore", str(receipt), "--json")
        self.assertEqual(code, 0, err)
        restored_summary = json.loads(out)
        self.assertEqual(restored_summary["restored_symlinks"], 4)
        self.assertEqual(restored_summary["restored_claude_enabled_plugins"], 8)

        self.assertTrue(os.path.islink(dangling_catalog))
        self.assertEqual(os.readlink(dangling_catalog), dangling_catalog_target)
        self.assertTrue(os.path.islink(dangling_legacy))
        self.assertEqual(os.readlink(dangling_legacy), dangling_legacy_target)
        self.assertTrue(os.path.islink(agents_plan))
        self.assertEqual(os.readlink(agents_plan), catalog_plan_skill)
        self.assertTrue(os.path.islink(codex_plan))
        self.assertEqual(os.readlink(codex_plan), catalog_plan_skill)

        after_restore = json.loads(claude_settings.read_text(encoding="utf-8"))
        self.assertEqual(after_restore["theme"], "dark")
        self.assertEqual(after_restore["userAddedSetting"], "keep-me")
        self.assertTrue(after_restore["enabledPlugins"]["brand-new@official"])
        for pkg in install_client.RETIRED_PACKAGES:
            self.assertIs(after_restore["enabledPlugins"][f"{pkg}@synced"], False)

    def test_antigravity_readlink_wins_over_stale_manifest(self) -> None:
        gemini_skills = self.home / ".gemini" / "skills"
        gemini_skills.mkdir(parents=True)
        redirected = gemini_skills / "work"
        foreign_missing = str(self.base / "foreign-missing" / "skills" / "work")
        os.symlink(foreign_missing, redirected)
        # Stale manifest still claims it points to catalog
        _write_json(
            self.home / ".gemini" / ".infiquetra-skills.json",
            {
                "schema": install_client.GEMINI_SCHEMA,
                "links": [
                    {
                        "target": str(self.catalog / "plugins" / "saga" / "skills" / "work"),
                        "link": str(redirected),
                    }
                ],
            },
        )
        receipt = self.base / "receipt.json"
        code, out, err = self._invoke("--apply", "--receipt", str(receipt), "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["counts"]["antigravity_dangling"], 0)
        self.assertTrue(os.path.islink(redirected))
        self.assertEqual(os.readlink(redirected), foreign_missing)

    def test_claude_preserves_when_synced_in_extra_known_marketplaces(self) -> None:
        settings_path = self.home / ".claude" / "settings.json"
        _write_json(
            settings_path,
            {
                "extraKnownMarketplaces": {"synced": {"source": {"source": "claudeai"}}},
                "enabledPlugins": {"saga@synced": False, "redis-channel@synced": False},
            },
        )
        receipt = self.base / "receipt.json"
        code, out, err = self._invoke("--apply", "--receipt", str(receipt), "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["counts"]["claude_disabled_synced"], 0)
        kept = json.loads(settings_path.read_text(encoding="utf-8"))["enabledPlugins"]
        self.assertIn("saga@synced", kept)
        self.assertIn("redis-channel@synced", kept)

    def test_claude_non_retired_synced_manifest_ownership_matrix(self) -> None:
        settings_path = self.home / ".claude" / "settings.json"
        _write_json(
            settings_path,
            {
                "enabledPlugins": {
                    "deploy@synced": False,
                    "mismatched@synced": False,
                    "foreign@synced": False,
                    "malformed@synced": False,
                    "missing@synced": False,
                }
            },
        )
        synced = self.home / ".claude" / "plugins" / "synced"
        # Matching Infiquetra author -> owned
        _write_json(
            synced / "deploy" / ".claude-plugin" / "plugin.json",
            {"name": "deploy", "author": {"name": "Infiquetra", "email": "hello@infiquetra.com"}},
        )
        # Mismatched name -> preserve
        _write_json(
            synced / "mismatched" / ".claude-plugin" / "plugin.json",
            {"name": "other-name", "author": {"name": "Infiquetra"}},
        )
        # Foreign author -> preserve
        _write_json(
            synced / "foreign" / ".claude-plugin" / "plugin.json",
            {"name": "foreign", "author": {"name": "Example Corp"}},
        )
        # Malformed JSON -> preserve
        bad = synced / "malformed" / ".claude-plugin" / "plugin.json"
        bad.parent.mkdir(parents=True)
        bad.write_text("{broken json\n", encoding="utf-8")

        receipt = self.base / "receipt.json"
        code, out, err = self._invoke("--apply", "--receipt", str(receipt), "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["counts"]["claude_disabled_synced"], 1)
        self.assertEqual(data["claude_settings"][0]["key"], "deploy@synced")
        remaining = json.loads(settings_path.read_text(encoding="utf-8"))["enabledPlugins"]
        self.assertNotIn("deploy@synced", remaining)
        for kept in ("mismatched@synced", "foreign@synced", "malformed@synced", "missing@synced"):
            self.assertIn(kept, remaining)

    def test_codex_preserves_non_authoritative_and_foreign_and_real_dir_cases(self) -> None:
        catalog_plan_skill = str(self.catalog / "plugins" / "plan" / "skills" / "plan")

        # Case A: Same-name marketplace points to ANOTHER checkout -> preserve
        other_catalog = self.base / "other-catalog"
        self._seed_catalog(other_catalog)
        self._seed_authoritative_codex_plan(catalog=other_catalog)
        agents_plan = self.home / ".agents" / "skills" / "plan"
        agents_plan.parent.mkdir(parents=True)
        os.symlink(catalog_plan_skill, agents_plan)
        code, out, err = self._invoke("--dry-run", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["counts"]["codex_duplicate_plan"], 0)

        # Case B: Authoritative marketplace, but hooks missing -> preserve
        self._seed_authoritative_codex_plan(catalog=self.catalog)
        (self.home / ".codex" / "hooks.json").unlink()
        code, out, err = self._invoke("--dry-run", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["counts"]["codex_duplicate_plan"], 0)

        # Case C: Authoritative with hooks, real dir & dedicated codex-plugins & foreign link -> preserve
        self._seed_authoritative_codex_plan(catalog=self.catalog)
        agents_plan.unlink()
        agents_plan.mkdir()
        (agents_plan / "SKILL.md").write_text("user skill\n", encoding="utf-8")
        codex_dedicated = self.base / "infiquetra-codex-plugins" / "plugins" / "plan" / "skills" / "plan"
        codex_dedicated.mkdir(parents=True)
        codex_plan = self.home / ".codex" / "skills" / "plan"
        codex_plan.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(str(codex_dedicated), codex_plan)

        receipt = self.base / "receipt.json"
        code, out, err = self._invoke("--apply", "--receipt", str(receipt), "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["counts"]["codex_duplicate_plan"], 0)
        self.assertTrue(agents_plan.is_dir() and not agents_plan.is_symlink())
        self.assertTrue(os.path.islink(codex_plan))


if __name__ == "__main__":
    unittest.main()
