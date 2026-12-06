"""Exercise single-checkout and workspace placement through the installer CLI."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_repo
import port_config

INSTALLER = ROOT / "scripts/install_client.py"
PACKAGE = "web-and-prototype"
SKILLS = ("frontend-design", "modern-web-guidance", "prototype-spike")
DOMAIN_SKILLS = {
    "aws-serverless-polyglot": ("cdk-polyglot-lambda", "dynamodb-multitenant-guard"),
    "eval-driven-dev": ("eval-corpus-hygiene", "model-routing-sweep"),
    "macos-guest-uat": ("native-window-audit", "utm-guest-session"),
    "rust-native-ffi": ("native-cockpit-perf", "rust-ffi-determinism"),
    PACKAGE: SKILLS,
}


class RepoScopeTest(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.checkout("first", "Infiquetra/Galdris")

    def checkout(self, name, slug, *, workspace=None):
        child = (workspace if workspace is not None else self.workspace) / name
        subprocess.run(["git", "init", "-q", str(child)], check=True)
        if slug:
            subprocess.run(["git", "-C", str(child), "remote", "add", "origin",
                            f"https://github.com/{slug}.git"], check=True)
        return child

    def invoke(self, *args):
        return subprocess.run(
            [sys.executable, str(INSTALLER), "--catalog", str(ROOT), *map(str, args)],
            capture_output=True, text=True, check=False,
        )

    def test_target_repo_creates_cursor_and_claude_relative_symlinks(self):
        args = ("--target-repo", self.target)
        result = self.invoke(*args, "--execute")
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = json.loads((self.target / ".claude/settings.json").read_text())
        self.assertTrue(settings["enabledPlugins"][f"{PACKAGE}@infiquetra-agent-plugins"])
        for name in SKILLS:
            for client in (".cursor", ".claude"):
                link = self.target / client / "skills" / name
                self.assertEqual(os.readlink(link), f"../../.agents/skills/{name}")
                source = ROOT / "plugins" / PACKAGE / "skills" / name / "SKILL.md"
                self.assertEqual((link / "SKILL.md").read_bytes(), source.read_bytes())
        # Exercise upgrades from an older single-link install, and repair in either direction.
        name = SKILLS[0]
        for client in (".cursor", ".claude"):
            (self.target / client / "skills" / name).unlink()
            (self.target / ".agents/skills" / name / "SKILL.md").write_text("stale")
            self.assertEqual(self.invoke(*args, "--execute").returncode, 0)
            self.assertEqual(self.invoke(*args, "--check").returncode, 0)

    def test_target_repo_refuses_unmanaged_cursor_skill_collision(self):
        for kind in ("file", "directory", "foreign symlink"):
            with self.subTest(kind=kind):
                repo = self.checkout(kind, "infiquetra/galdris")
                conflict = repo / ".cursor/skills" / SKILLS[-1]
                conflict.parent.mkdir(parents=True)
                if kind == "file":
                    conflict.write_text("local skill")
                elif kind == "directory":
                    conflict.mkdir()
                else:
                    conflict.symlink_to("../../foreign")
                result = self.invoke("--target-repo", repo, "--execute")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"refusing to replace {conflict}", result.stderr)
                self.assertTrue(os.path.lexists(conflict))
                self.assertFalse((repo / ".agents").exists())
                self.assertFalse((repo / ".claude").exists())
                self.assertEqual(list(conflict.parent.iterdir()), [conflict])

    def test_target_repo_refuses_cursor_symlink_escape(self):
        outside = self.workspace / "outside"
        outside.mkdir()
        (self.target / ".cursor").symlink_to(outside, target_is_directory=True)
        result = self.invoke("--target-repo", self.target, "--execute")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink", result.stderr)
        self.assertFalse((self.target / ".agents").exists())
        self.assertFalse((self.target / ".claude").exists())
        self.assertEqual(list(outside.iterdir()), [])

    def test_workspace_batch_syncs_matching_origin_repos_and_skips_non_targets(self):
        second = self.checkout("second", "infiquetra/home-lab")
        unrelated = self.checkout("galdris", "example/galdris")
        no_origin = self.checkout("no-origin", None)
        local_origin = self.checkout("local-origin", None)
        subprocess.run(["git", "-C", str(local_origin), "remote", "add", "origin",
                        "infiquetra/galdris"], check=True)
        plain = self.workspace / "plain"
        plain.mkdir()
        nested = self.checkout("plain/nested", "infiquetra/galdris")
        args = ("--workspace", self.workspace)
        dry = self.invoke(*args, "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertFalse((self.target / ".agents").exists())
        result = self.invoke(*args, "--execute")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"skipping {unrelated} (example/galdris: no matching repo-scoped packages)",
                      result.stdout)
        for child in (plain, no_origin, local_origin):
            self.assertIn(f"skipping {child} (not a git checkout with GitHub origin)", result.stdout)
        for skipped in (nested, plain, no_origin, local_origin, unrelated):
            self.assertFalse((skipped / ".agents").exists())
        self.assertTrue((second / ".cursor/skills/unifi-network/SKILL.md").is_file())
        self.assertTrue((self.target / ".cursor/skills/frontend-design/SKILL.md").is_file())
        self.assertEqual(self.invoke(*args, "--check").returncode, 0)

    def test_workspace_check_fails_when_no_checkouts_match(self):
        workspace = self.workspace / "unmatched"
        workspace.mkdir()
        for non_target in (False, True):
            with self.subTest(non_target=non_target):
                if non_target:
                    self.checkout("unmatched/other", "example/galdris")
                result = self.invoke("--workspace", workspace, "--check")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("no matching checkouts", result.stderr)

    def test_domain_packs_keep_all_skills_implicit_and_concise(self):
        for package, names in DOMAIN_SKILLS.items():
            with self.subTest(package=package):
                self.assertEqual(port_config.package_installation_scope(ROOT, package), "repo")
                self.assertFalse(port_config.package_explicit_only_skills(ROOT, package))
                documents = sorted((ROOT / "plugins" / package / "skills").glob("*/SKILL.md"))
                self.assertCountEqual([doc.parent.name for doc in documents], names)
                for document in documents:
                    with self.subTest(skill=document.parent.name):
                        text = document.read_text(encoding="utf-8")
                        self.assertLessEqual(len(text.splitlines()), 220)
                        fields = check_repo.read_frontmatter(text)
                        self.assertIsNotNone(fields)
                        self.assertLessEqual(len(fields["description"]), 250)

    def test_workspace_combine_multi_pack_targets_zero_collisions_and_router_budget(self):
        targets = {
            "argus": ("rust-native-ffi", "eval-driven-dev", "macos-guest-uat"),
            "sovereign-circuit": (PACKAGE, "rust-native-ffi", "macos-guest-uat"),
            "infiquetra-company": ("rust-native-ffi", "macos-guest-uat"),
            "mimir": ("rust-native-ffi", "macos-guest-uat"),
            "campps-web-app": (PACKAGE, "aws-serverless-polyglot"),
        }
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in targets:
            self.checkout(name, f"infiquetra/{name}", workspace=scratch)
        unmanaged = scratch / "mimir/.cursor/skills/alidade-visual-qa/SKILL.md"
        unmanaged.parent.mkdir(parents=True)
        sentinel = b"# Local visual QA\r\nPreserve these exact bytes.\r\n"
        unmanaged.write_bytes(sentinel)

        # Later packs also target some of these repositories. This case pins the
        # five domain packs' combination, so it selects exactly those five.
        selected = [argument for package in DOMAIN_SKILLS for argument in ("--package", package)]
        for mode in ("--execute", "--check"):
            result = self.invoke("--workspace", scratch, *selected, mode)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(unmanaged.read_bytes(), sentinel)

        tier1 = []
        for plugin in check_repo.plugin_directories(ROOT):
            if port_config.package_installation_scope(ROOT, plugin.name) == "repo":
                continue
            explicit = port_config.package_explicit_only_skills(ROOT, plugin.name)
            for document in (plugin / "skills").glob("*/SKILL.md"):
                if document.parent.name not in explicit:
                    fields = check_repo.read_frontmatter(document.read_text(encoding="utf-8"))
                    tier1.append((document.parent.name, fields["description"]))
        global_size = check_repo.implicit_listing_size(tier1)
        self.assertEqual(global_size, 1800)
        self.assertLess(global_size, 6000)

        market = "infiquetra-agent-plugins"
        for name, packages in targets.items():
            with self.subTest(repo=name):
                repo = scratch / name
                skills = repo / ".agents/skills"
                expected = [skill for pkg in packages for skill in DOMAIN_SKILLS[pkg]]
                # Keep duplicates in the expectation so a name shared by two packs fails.
                self.assertCountEqual([entry.name for entry in skills.iterdir()], expected)
                for client in (".claude", ".cursor"):
                    local = [unmanaged.parent.name] if (name, client) == ("mimir", ".cursor") else []
                    links = (repo / client / "skills").iterdir()
                    self.assertCountEqual([link.name for link in links], expected + local)
                settings = json.loads((repo / ".claude/settings.json").read_text(encoding="utf-8"))
                self.assertIn(market, settings["extraKnownMarketplaces"])
                enabled = settings["enabledPlugins"]
                self.assertEqual(set(enabled), {f"{pkg}@{market}" for pkg in packages})
                for value in enabled.values():
                    self.assertIs(value, True)

                repo_pairs = []
                for skill in expected:
                    document = skills / skill / "SKILL.md"
                    self.assertTrue(document.is_file(), document)
                    fields = check_repo.read_frontmatter(document.read_text(encoding="utf-8"))
                    repo_pairs.append((skill, fields["description"]))
                    for client in (".claude", ".cursor"):
                        link = repo / client / "skills" / skill
                        self.assertEqual(os.readlink(link), f"../../.agents/skills/{skill}")
                self.assertLess(check_repo.implicit_listing_size(tier1 + repo_pairs), 7000)

    def test_workspace_with_package_skips_children_outside_its_target_repos(self):
        excluded = self.checkout("other", "infiquetra/home-lab")
        args = ("--workspace", self.workspace, "--execute", "--package")
        invalid = self.invoke(*args, "plan")
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn("plan is not repo-scoped", invalid.stderr)
        self.assertFalse((self.target / ".agents").exists())
        result = self.invoke(*args, PACKAGE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"workspace: skipping {excluded}", result.stdout)
        self.assertFalse((excluded / ".agents").exists())
        self.assertTrue((self.target / ".claude/skills/prototype-spike/SKILL.md").is_file())

    def test_workspace_continues_past_colliding_child_and_exits_nonzero(self):
        middle = self.checkout("middle", "infiquetra/teacher-agent")
        last = self.checkout("third", "infiquetra/caliber-web")
        conflict = middle / ".cursor/skills" / SKILLS[-1]
        conflict.mkdir(parents=True)
        args = ("--workspace", self.workspace)
        result = self.invoke(*args, "--execute")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"repo: {middle}: refusing to replace {conflict}", result.stderr)
        self.assertTrue(conflict.is_dir())
        self.assertFalse((middle / ".agents").exists())
        self.assertFalse((middle / ".claude").exists())
        for synced in (self.target, last):
            self.assertTrue((synced / ".cursor/skills" / SKILLS[-1] / "SKILL.md").is_file())
        self.assertEqual(self.invoke(*args, "--check").returncode, 1)

    def test_workspace_check_returns_nonzero_when_repo_skill_drifts(self):
        self.checkout("last", "infiquetra/caliber-web")
        args = ("--workspace", self.workspace)
        self.assertEqual(self.invoke(*args, "--execute").returncode, 0)
        self.assertEqual(self.invoke(*args, "--check").returncode, 0)
        stale = self.target / ".agents/skills/frontend-design/SKILL.md"
        stale.write_text("stale")
        self.assertEqual(self.invoke(*args, "--check").returncode, 1)
        self.assertEqual(stale.read_text(), "stale")
