"""Exercise the shadow-skill migration manifest and the workspace reconciler.

Every checkout here is a scratch directory. The reconciler and the installer
are run the way an operator runs them, as commands.
"""

import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_repo  # noqa: E402
import port_config  # noqa: E402
import reconcile_workspace_skills as reconciler  # noqa: E402

RECONCILER = ROOT / "scripts/reconcile_workspace_skills.py"
INSTALLER = ROOT / "scripts/install_client.py"
MANIFEST = ROOT / "schemas/shadow-skill-migrations.json"
BACKUP_ROOT = ".agents/.reconcile-backup"

# The 2026-12-05 census of twelve checkouts, restated so a dropped entry fails here.
CENSUS_PAIRS = {
    "caliber-android": 3,
    "ai-research-lab": 8,
    "home-lab": 6,
    "infiquetra-company": 5,
    "infiquetra-herdr-console": 3,
    "mimir": 3,
    "talaria": 4,
    "sovereign-circuit": 18,
    "sovereign-circuit-context-library": 8,
    "ai-native-engine": 11,
    "galdris": 16,
    "personal_arcade": 25,
}
CENSUS_PAIRS_SHA256 = "3e21101d0e240ddd78e9b3473fd258b8d251f3a9f865f5a7e4d619feda1558d0"
ACTION_COUNTS = {
    "purge": 20,
    "adopt-to-catalog": 43,
    "normalize-1p-symlinks": 17,
    "report-manual-review": 4,
    "preserve": 26,
}
PURGED = {
    "personal_arcade": {
        "fps-shooter", "input-systems", "level-design", "physics-tuning", "platformer", "puzzle",
        "router", "shader-programming", "unreal-behavior-trees", "unreal-blueprints",
        "unreal-cpp-gameplay", "unreal-enhanced-input", "unreal-niagara", "unreal-packaging",
    },
    "caliber-android": {"kotlin-tooling-agp9-migration"},
    "ai-research-lab": {"cmake", "rust-best-practices", "tauri-v2"},
    "infiquetra-company": {"gemini-frontend-design", "impeccable"},
}
FIRST_PARTY = {
    "mimir": {"alidade-ui-design", "alidade-visual-qa", "alidade-wgpu-viz"},
    "infiquetra-company": {"company-gpui-charts", "company-visual-qa"},
    "infiquetra-herdr-console": {"herdr-gpui-charts", "herdr-mod-contract", "herdr-visual-qa"},
    "ai-native-engine": {"asset-foundry"},
    "galdris": {"android-edge-to-edge-and-haptics", "arcade-wave-and-daily-run",
                "ios-native-game-target", "touch-gesture-input"},
    "talaria": {"rust-performance", "tui-design", "tui-test", "tui-usability-review"},
}
MANUAL_REVIEW = {
    "home-lab": {"grafana-core", "grafana-datasources", "grafana-lgtm", "grafana-plugins"},
}
NON_SKILL_FILES = {
    ("infiquetra-company", "LICENSE-Apache-2.0"),
    ("sovereign-circuit", "LICENSE"),
    ("sovereign-circuit", "NOTICE"),
    ("sovereign-circuit-context-library", "LICENSE"),
    ("sovereign-circuit-context-library", "NOTICE"),
    ("ai-native-engine", "NOTICE.md"),
    ("galdris", "LICENSE"),
    ("galdris", "NOTICE"),
}
ADOPTED_PER_REPOSITORY = {
    "caliber-android": 2,
    "ai-research-lab": 2,
    "sovereign-circuit": 14,
    "sovereign-circuit-context-library": 6,
    "ai-native-engine": 9,
    "galdris": 10,
}
ADOPTION_PACKAGES = {"vendor-android", "vendor-deepmind-mujoco", "vendor-gamedev-skills"}


def pairs(grouped):
    return {(repo, skill) for repo, skills in grouped.items() for skill in skills}


def skill_text(name, body="Fixture body.\n"):
    return f"---\nname: {name}\ndescription: Fixture copy of {name}.\n---\n\n# {name}\n\n{body}"


def snapshot(root):
    """Every path below ``root`` with its type, permission bits, and bytes or link target."""
    found = {}
    for directory, directories, files in os.walk(root):
        for name in (*directories, *files):
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                found[relative] = ("link", os.readlink(path))
            elif stat.S_ISDIR(mode):
                found[relative] = ("directory", stat.S_IMODE(mode))
            else:
                found[relative] = ("file", stat.S_IMODE(mode), path.read_bytes())
    return found


class ManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        cls.manifest = reconciler.load_manifest(MANIFEST)
        cls.catalog = reconciler.load_catalog(ROOT)

    def by_action(self, action):
        return {(e.repo_key, e.skill) for e in self.manifest.entries if e.action == action}

    def test_manifest_accounts_for_all_110_census_pairs_in_twelve_repositories(self):
        entries = self.manifest.entries
        self.assertEqual(len(entries), 110)
        self.assertEqual(sum(CENSUS_PAIRS.values()), 110)
        counted = {key: 0 for key in CENSUS_PAIRS}
        for entry in entries:
            counted[entry.repo_key] += 1
        self.assertEqual(counted, CENSUS_PAIRS)
        names = [f"{entry.repo_key}/{entry.skill}" for entry in entries]
        self.assertEqual(len(set(names)), 110)
        digest = hashlib.sha256("".join(f"{n}\n" for n in sorted(names)).encode()).hexdigest()
        self.assertEqual(digest, CENSUS_PAIRS_SHA256)
        self.assertEqual(self.document["census"]["pairs_sha256"], CENSUS_PAIRS_SHA256)
        self.assertEqual(self.document["schema_version"], "1")
        actions = {action: len(self.by_action(action)) for action in reconciler.ACTIONS}
        self.assertEqual(actions, ACTION_COUNTS)
        self.assertEqual(sum(ACTION_COUNTS.values()), 110)

    def test_repositories_match_by_exact_origin_except_personal_arcade(self):
        repositories = {r.key: r for r in self.manifest.repositories}
        self.assertEqual(set(repositories), set(CENSUS_PAIRS))
        for key, repository in repositories.items():
            if key == "personal_arcade":
                self.assertEqual(
                    (repository.slug, repository.directory, repository.require_git_origin),
                    (None, "personal_arcade", False),
                )
            else:
                self.assertEqual(
                    (repository.slug, repository.directory, repository.require_git_origin),
                    (f"infiquetra/{key}", None, True),
                )

    def test_each_action_names_exactly_the_audited_skills(self):
        self.assertEqual(self.by_action("purge"), pairs(PURGED))
        self.assertEqual(self.by_action("normalize-1p-symlinks"), pairs(FIRST_PARTY))
        self.assertEqual(self.by_action("report-manual-review"), pairs(MANUAL_REVIEW))
        entries = {(e.repo_key, e.skill): e for e in self.manifest.entries}
        files = {key for key, e in entries.items()
                 if e.action == "preserve" and e.expected_name is None}
        self.assertEqual(files, NON_SKILL_FILES)
        for key in pairs(MANUAL_REVIEW):
            self.assertIsNone(entries[key].expected_name)
        for key, entry in entries.items():
            if entry.action in reconciler.ACTING_ACTIONS:
                self.assertEqual(entry.expected_name, entry.skill, key)
        # Copies in repositories no catalog package targets stay where they are.
        for key in (("personal_arcade", "game-feel"), ("ai-research-lab", "rerun-docs"),
                    ("ai-research-lab", "threejs-performance"),
                    ("ai-research-lab", "threejs-react-three-fiber"),
                    ("sovereign-circuit", "typesafe-ai"), ("sovereign-circuit", "steam-publish"),
                    ("home-lab", "ansible-deploy-commands"), ("home-lab", "matrix-runs")):
            self.assertEqual(entries[key].action, "preserve", key)

    def test_every_adoption_names_a_catalog_skill_that_targets_its_repository(self):
        repositories = {r.key: r for r in self.manifest.repositories}
        adopted = [e for e in self.manifest.entries if e.action == "adopt-to-catalog"]
        counted = {}
        for entry in adopted:
            counted[entry.repo_key] = counted.get(entry.repo_key, 0) + 1
            self.assertIn(entry.catalog_package, ADOPTION_PACKAGES)
            document = (ROOT / "plugins" / entry.catalog_package / "skills"
                        / entry.catalog_skill / "SKILL.md")
            self.assertTrue(document.is_file(), document)
            fields = check_repo.read_frontmatter(document.read_text(encoding="utf-8"))
            self.assertEqual(fields["name"], entry.catalog_skill)
            self.assertEqual(entry.expected_name, entry.catalog_skill)
            targets = port_config.package_target_repos(ROOT, entry.catalog_package)
            self.assertIn(repositories[entry.repo_key].slug, targets, entry)
        self.assertEqual(counted, ADOPTED_PER_REPOSITORY)
        self.assertEqual({e.catalog_package for e in adopted}, ADOPTION_PACKAGES)

    def test_a_copy_is_adopted_exactly_when_the_installer_would_place_that_name(self):
        # Anything else left in place under a catalog skill's name would block the installer.
        for repository in self.manifest.repositories:
            placed = set(self.catalog.skills_for((repository.slug or "").lower()))
            for entry in self.manifest.entries_for(repository.key).values():
                if entry.action == "purge":
                    continue
                self.assertEqual(entry.skill in placed, entry.action == "adopt-to-catalog",
                                 (repository.key, entry.skill))

    def test_manifest_shape_is_closed(self):
        def broken(change):
            document = copy.deepcopy(self.document)
            change(document)
            with self.assertRaises(reconciler.ManifestError):
                reconciler.parse_manifest(document)

        def entry(document, repo, skill):
            return next(e for e in document["entries"]
                        if (e["repo_key"], e["skill_name"]) == (repo, skill))

        reconciler.parse_manifest(copy.deepcopy(self.document))
        broken(lambda d: d.update(extra=True))
        broken(lambda d: d.update(schema_version="2"))
        broken(lambda d: d["census"].update(extra=1))
        broken(lambda d: d["entries"].pop())
        broken(lambda d: d["entries"].append(dict(d["entries"][0])))
        broken(lambda d: d["entries"][0].update(skill_name="renamed"))
        broken(lambda d: d["entries"][0].update(skill_name="../outside"))
        # Only the digest of pair names notices a preserved entry that was renamed.
        broken(lambda d: entry(d, "personal_arcade", "game-feel").update(skill_name="renamed"))
        broken(lambda d: d["entries"][0].update(action="delete"))
        broken(lambda d: d["entries"][0].update(owner="someone"))
        broken(lambda d: d["entries"][0].pop("expected_frontmatter_name"))
        broken(lambda d: d["entries"][0].update(repo_key="undeclared"))
        broken(lambda d: entry(d, "caliber-android", "agp-9-upgrade").pop("catalog_package"))
        broken(lambda d: entry(d, "caliber-android", "agp-9-upgrade").update(
            catalog_skill="wear-compose-m3"))
        broken(lambda d: entry(d, "personal_arcade", "puzzle").update(
            catalog_package="vendor-gamedev-skills", catalog_skill="puzzle"))
        broken(lambda d: entry(d, "personal_arcade", "puzzle").update(
            expected_frontmatter_name=None))
        broken(lambda d: entry(d, "personal_arcade", "game-feel").update(
            action="adopt-to-catalog", catalog_package="vendor-gamedev-skills",
            catalog_skill="game-feel"))
        broken(lambda d: entry(d, "home-lab", "grafana-core").update(
            expected_frontmatter_name="grafana-core"))
        broken(lambda d: entry(d, "mimir", "alidade-ui-design").update(expected_markers=["x"]))
        broken(lambda d: entry(d, "personal_arcade", "puzzle").update(expected_markers=[]))
        broken(lambda d: d["repositories"][0].update(repo_dir="caliber-android"))
        broken(lambda d: d["repositories"][0].update(require_git_origin=False))
        broken(lambda d: d["repositories"][0].update(repo_slug="not a slug"))
        broken(lambda d: d["repositories"][-1].update(require_git_origin=True))
        broken(lambda d: d["repositories"].append(dict(d["repositories"][0])))
        broken(lambda d: d["repositories"].append(
            {"repo_key": "unused", "repo_slug": "infiquetra/unused", "require_git_origin": True}))

    def test_a_duplicated_json_key_is_refused(self):
        text = MANIFEST.read_text(encoding="utf-8").replace(
            '"schema_version": "1",', '"schema_version": "1",\n  "schema_version": "1",', 1)
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "manifest.json"
            path.write_text(text, encoding="utf-8")
            with self.assertRaisesRegex(reconciler.ManifestError, "duplicate JSON key"):
                reconciler.load_manifest(path)


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.workspace = self.scratch / "workspace"
        self.workspace.mkdir()
        self.outside = self.scratch / "outside"
        self.outside.mkdir()

    def checkout(self, name, slug=None):
        child = self.workspace / name
        subprocess.run(["git", "init", "-q", str(child)], check=True)
        if slug:
            subprocess.run(["git", "-C", str(child), "remote", "add", "origin",
                            f"https://github.com/{slug}.git"], check=True)
        return child

    def commit(self, *checkouts):
        for child in checkouts:
            subprocess.run(["git", "-C", str(child), "add", "-A"], check=True)
            subprocess.run(
                ["git", "-C", str(child), "-c", "user.name=Fixture",
                 "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                 "commit", "-q", "--no-verify", "-m", "fixture"],
                check=True,
            )

    def skill(self, checkout, harness, name, *, frontmatter=None, body="Fixture body.\n"):
        directory = checkout / f".{harness}" / "skills" / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(skill_text(frontmatter or name, body), encoding="utf-8")
        return directory

    def link(self, checkout, harness, name, target=None):
        path = checkout / f".{harness}" / "skills" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target or f"../../.agents/skills/{name}", path)
        return path

    def shadow(self, checkout, name, **kwargs):
        """The usual hand-made layout: a copy under .agents and a link under .claude."""
        directory = self.skill(checkout, "agents", name, **kwargs)
        self.link(checkout, "claude", name)
        return directory

    def reconcile(self, *args, manifest=None):
        command = [sys.executable, str(RECONCILER), "--workspace", str(self.workspace),
                   "--catalog", str(ROOT)]
        if manifest is not None:
            command += ["--manifest", str(manifest)]
        return subprocess.run([*command, *map(str, args)], capture_output=True, text=True,
                              check=False)

    def install(self, *args):
        return subprocess.run(
            [sys.executable, str(INSTALLER), "--catalog", str(ROOT), "--workspace",
             str(self.workspace), *map(str, args)],
            capture_output=True, text=True, check=False,
        )

    def execute(self, *args, manifest=None):
        """Run ``--execute --json`` and return ``(result, document)``."""
        result = self.reconcile("--execute", "--json", *args, manifest=manifest)
        return result, json.loads(result.stdout)

    def states(self, document, repo_key):
        checkout = next(c for c in document["checkouts"] if c["repo_key"] == repo_key)
        return {entry["skill"]: entry["state"] for entry in checkout["entries"]}

    def assert_canonical_links(self, checkout, name):
        for harness in ("claude", "cursor"):
            link = checkout / f".{harness}" / "skills" / name
            self.assertTrue(link.is_symlink(), link)
            self.assertEqual(os.readlink(link), f"../../.agents/skills/{name}")


class ReconcilerTest(WorkspaceCase):
    def test_purge_removes_only_declared_unreal_and_wrong_stack_skills_with_matching_frontmatter(
        self,
    ):
        arcade = self.workspace / "personal_arcade"
        arcade.mkdir()
        for name in ("unreal-blueprints", "fps-shooter", "game-feel", "my-own-skill"):
            self.skill(arcade, "agents", name)
        # Declared for purge by name, but the document says it is something else.
        renamed = self.skill(arcade, "agents", "platformer", frontmatter="my-platformer")
        android = self.checkout("caliber-android", "infiquetra/caliber-android")
        self.shadow(android, "kotlin-tooling-agp9-migration")
        # Declared for purge, but one placement is a link to some other directory.
        lab = self.checkout("ai-research-lab", "infiquetra/ai-research-lab")
        self.skill(lab, "agents", "tauri-v2")
        (lab / "docs/tauri").mkdir(parents=True)
        self.link(lab, "claude", "tauri-v2", target="../../docs/tauri")
        self.commit(android, lab)
        # Same bytes, older timestamp: git status would refresh the index if it could write.
        os.utime(android / ".agents/skills/kotlin-tooling-agp9-migration/SKILL.md", (1, 1))
        before = snapshot(self.workspace)

        dry_run = self.reconcile()
        self.assertEqual(dry_run.returncode, 0, dry_run.stderr)
        self.assertIn("move .agents/skills/unreal-blueprints", dry_run.stdout)
        self.assertEqual(snapshot(self.workspace), before)
        self.assertEqual(self.reconcile("--check").returncode, 1)
        self.assertEqual(snapshot(self.workspace), before)

        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        run_id = document["run_id"]
        for name in ("unreal-blueprints", "fps-shooter"):
            self.assertFalse((arcade / ".agents/skills" / name).exists())
            staged = arcade / BACKUP_ROOT / run_id / "payload/.agents/skills" / name / "SKILL.md"
            self.assertEqual(staged.read_text(encoding="utf-8"), skill_text(name))
        for placement in (".agents/skills", ".claude/skills"):
            path = android / placement / "kotlin-tooling-agp9-migration"
            self.assertFalse(os.path.lexists(path), path)
        self.assertEqual((arcade / BACKUP_ROOT / ".gitignore").read_text(encoding="utf-8"), "*\n")
        # The backup ignores itself, so the checkout shows only the two removed paths.
        status = subprocess.run(["git", "-C", str(android), "status", "--porcelain"],
                                capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(sorted(status),
                         [" D .agents/skills/kotlin-tooling-agp9-migration/SKILL.md",
                          " D .claude/skills/kotlin-tooling-agp9-migration"])
        # Everything not declared, and the copy whose name did not match, is byte-identical.
        after = snapshot(self.workspace)
        for relative, recorded in before.items():
            if "/.git/" in relative:
                continue
            gone = any(f"skills/{name}" in relative for name in
                       ("unreal-blueprints", "fps-shooter", "kotlin-tooling-agp9-migration"))
            if not gone:
                self.assertEqual(after[relative], recorded, relative)
        self.assertEqual((renamed / "SKILL.md").read_text(encoding="utf-8"),
                         skill_text("my-platformer"))
        self.assertEqual(self.states(document, "ai-research-lab")["tauri-v2"], "skipped")
        self.assertEqual(os.readlink(lab / ".claude/skills/tauri-v2"), "../../docs/tauri")
        self.assertFalse((lab / BACKUP_ROOT).exists())
        states = self.states(document, "personal_arcade")
        self.assertEqual(states["unreal-blueprints"], "applied")
        self.assertEqual(states["platformer"], "skipped")
        self.assertEqual(states["game-feel"], "reported")
        arcade_report = next(c for c in document["checkouts"] if c["repo_key"] == "personal_arcade")
        self.assertEqual(arcade_report["unlisted"],
                         [{"name": "my-own-skill", "placements": [".agents/skills"],
                           "state": "unlisted"}])
        # The mismatched copy is still declared for purge, so the check keeps failing.
        check = self.reconcile("--check")
        self.assertEqual(check.returncode, 1)
        self.assertIn("declares frontmatter name 'my-platformer'", check.stderr)

    def test_preserves_frontmatterless_grafana_dirs_even_with_local_files(self):
        home_lab = self.checkout("home-lab", "infiquetra/home-lab")
        core = home_lab / ".agents/skills/grafana-core"
        (core / "dashboards").mkdir(parents=True)
        (core / "dashboards/SKILL.md").write_text(skill_text("dashboards"), encoding="utf-8")
        (core / "notes.txt").write_text("local notes\n", encoding="utf-8")
        self.link(home_lab, "claude", "grafana-core")
        # A top-level document added later still does not license a deletion.
        self.shadow(home_lab, "grafana-plugins")
        (home_lab / ".agents/skills/grafana-lgtm").mkdir()
        self.skill(home_lab, "claude", "ansible-deploy-commands")
        self.commit(home_lab)
        (core / "scratch.json").write_text("{}\n", encoding="utf-8")
        before = snapshot(self.workspace)

        for mode in ((), ("--execute",), ("--execute", "--allow-dirty-shadow"), ("--check",)):
            with self.subTest(mode=mode):
                result = self.reconcile(*mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(snapshot(self.workspace), before)
                self.assertIn("report-manual-review grafana-core: reported (needs a person to "
                              "decide; left untouched;", result.stdout)
                self.assertIn("report-manual-review grafana-plugins: reported", result.stdout)
                self.assertIn("preserve ansible-deploy-commands: reported (preserved;",
                              result.stdout)
        self.assertFalse((home_lab / BACKUP_ROOT).exists())

    def test_refuses_unknown_unmanaged_skill_or_symlink_escape(self):
        with self.subTest("an unknown skill and a foreign link are left untouched"):
            talaria = self.checkout("talaria", "infiquetra/talaria")
            self.skill(talaria, "agents", "team-notes")
            (self.outside / "shared").mkdir()
            self.link(talaria, "claude", "shared-notes", target=str(self.outside / "shared"))
            self.commit(talaria)
            before = snapshot(self.workspace)
            result, document = self.execute()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(snapshot(self.workspace), before)
            report = next(c for c in document["checkouts"] if c["repo_key"] == "talaria")
            self.assertEqual({item["name"]: item["state"] for item in report["unlisted"]},
                             {"team-notes": "unlisted", "shared-notes": "unlisted"})
            self.assertIn("unlisted team-notes: not in the manifest; left untouched",
                          self.reconcile().stdout)

        arcade = self.workspace / "personal_arcade"
        arcade.mkdir()
        self.skill(arcade, "agents", "puzzle")
        android = self.checkout("caliber-android", "infiquetra/caliber-android")
        elsewhere = self.outside / "kotlin-tooling-agp9-migration"
        elsewhere.mkdir()
        (elsewhere / "SKILL.md").write_text(skill_text("kotlin-tooling-agp9-migration"),
                                            encoding="utf-8")

        def refused(label, message):
            with self.subTest(label):
                before = snapshot(self.scratch)
                for mode in ((), ("--check",), ("--execute",),
                             ("--execute", "--allow-dirty-shadow")):
                    result = self.reconcile(*mode)
                    self.assertEqual(result.returncode, 2, (mode, result.stdout, result.stderr))
                    self.assertIn(message, result.stderr)
                    self.assertEqual(snapshot(self.scratch), before, mode)
                # A valid purge elsewhere in the workspace did not run either.
                self.assertTrue((arcade / ".agents/skills/puzzle/SKILL.md").is_file())

        escaped = self.link(android, "claude", "kotlin-tooling-agp9-migration",
                            target=str(elsewhere))
        refused("a declared skill is a link out of the checkout", f"outside {android}")
        escaped.unlink()

        escaped = self.link(android, "agents", "kotlin-tooling-agp9-migration",
                            target="../../../../outside/kotlin-tooling-agp9-migration")
        refused("a relative link climbs out of the checkout", f"outside {android}")
        escaped.unlink()
        (android / ".agents/skills").rmdir()
        (android / ".agents").rmdir()

        (android / ".claude/skills").rmdir()
        os.symlink(self.outside, android / ".claude/skills")
        refused("a skills directory is itself a link", "is a symlink")
        (android / ".claude/skills").unlink()

        result = self.reconcile("--execute")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((arcade / ".agents/skills/puzzle").exists())

    def test_relocates_cursor_only_1p_skill_to_agents_and_links_claude_and_cursor(self):
        engine = self.checkout("ai-native-engine", "infiquetra/ai-native-engine")
        foundry = self.skill(engine, "cursor", "asset-foundry")
        (foundry / "scripts").mkdir()
        tool = foundry / "scripts/bake.py"
        tool.write_text("print('bake')\n", encoding="utf-8")
        tool.chmod(0o755)
        talaria = self.checkout("talaria", "infiquetra/talaria")
        self.shadow(talaria, "tui-design")
        mimir = self.checkout("mimir", "infiquetra/mimir")
        self.shadow(mimir, "alidade-ui-design")
        self.link(mimir, "cursor", "alidade-ui-design")
        console = self.checkout("infiquetra-herdr-console", "infiquetra/infiquetra-herdr-console")
        self.skill(console, "agents", "herdr-visual-qa")
        self.skill(console, "claude", "herdr-visual-qa")
        self.skill(console, "agents", "herdr-mod-contract")
        diverged = self.skill(console, "claude", "herdr-mod-contract", body="Edited here.\n")
        self.skill(console, "agents", "herdr-gpui-charts")
        self.link(console, "claude", "herdr-gpui-charts",
                  target=str(console / ".agents/skills/herdr-gpui-charts"))
        self.commit(engine, talaria, mimir, console)
        before = snapshot(self.workspace)

        self.assertEqual(self.reconcile("--check").returncode, 1)
        dry_run = self.reconcile()
        self.assertEqual(dry_run.returncode, 0, dry_run.stderr)
        self.assertIn("move .cursor/skills/asset-foundry -> .agents/skills/asset-foundry",
                      dry_run.stdout)
        self.assertEqual(snapshot(self.workspace), before)

        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        canonical = engine / ".agents/skills/asset-foundry"
        self.assertTrue(canonical.is_dir() and not canonical.is_symlink())
        self.assertEqual((canonical / "SKILL.md").read_text(encoding="utf-8"),
                         skill_text("asset-foundry"))
        self.assertEqual(stat.S_IMODE((canonical / "scripts/bake.py").stat().st_mode), 0o755)
        self.assert_canonical_links(engine, "asset-foundry")
        self.assertEqual((engine / ".cursor/skills/asset-foundry/scripts/bake.py").read_text(),
                         "print('bake')\n")
        self.assert_canonical_links(talaria, "tui-design")
        self.assert_canonical_links(console, "herdr-visual-qa")
        self.assert_canonical_links(console, "herdr-gpui-charts")
        self.assertEqual(self.states(document, "mimir")["alidade-ui-design"], "done")
        # A duplicate that differs is never replaced by a link.
        self.assertEqual(self.states(document, "infiquetra-herdr-console")["herdr-mod-contract"],
                         "skipped")
        self.assertEqual((diverged / "SKILL.md").read_text(encoding="utf-8"),
                         skill_text("herdr-mod-contract", "Edited here.\n"))
        self.assertFalse((console / ".cursor/skills/herdr-mod-contract").exists())
        self.assertEqual(self.reconcile("--check").returncode, 1)

        restored = self.reconcile("--restore", document["run_id"])
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(snapshot(self.workspace), before)

        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        for relative in (".claude/skills/herdr-mod-contract/SKILL.md",
                         ".claude/skills/herdr-mod-contract"):
            path = console / relative
            path.unlink() if path.is_file() else path.rmdir()
        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_canonical_links(console, "herdr-mod-contract")
        check = self.reconcile("--check")
        self.assertEqual(check.returncode, 0, check.stderr)
        again, document = self.execute()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIsNone(document["run_id"])


    def test_skips_dirty_or_customized_shadow_and_restores_staged_backup_on_install_failure(self):
        galdris = self.checkout("galdris", "infiquetra/galdris")
        names = ("game-feel", "audio-design", "save-systems")
        for name in names:
            self.shadow(galdris, name)
        self.commit(galdris)
        edited = skill_text("game-feel", "A local edit nobody committed.\n")
        (galdris / ".agents/skills/game-feel/SKILL.md").write_text(edited, encoding="utf-8")
        document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        entry = next(e for e in document["entries"]
                     if (e["repo_key"], e["skill_name"]) == ("galdris", "audio-design"))
        entry["expected_markers"] = ["license: MIT"]
        manifest = self.scratch / "manifest-with-markers.json"
        manifest.write_text(json.dumps(document), encoding="utf-8")
        before = snapshot(self.workspace)

        def placements():
            return {key: value for key, value in snapshot(galdris).items()
                    if any(f"skills/{name}" in key for name in names)}

        original = placements()

        # A dirty copy and a customized copy are skipped. The installer would refuse the
        # checkout while they remain, so the clean copy is not staged either.
        result, report = self.execute(manifest=manifest)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIsNone(report["run_id"])
        self.assertEqual(snapshot(self.workspace), before)
        states = self.states(report, "galdris")
        self.assertEqual({name: states[name] for name in names},
                         {"game-feel": "skipped", "audio-design": "skipped",
                          "save-systems": "blocked"})
        details = {e["skill"]: e["detail"] for e in report["checkouts"][0]["entries"]}
        self.assertIn("git status reports uncommitted changes", details["game-feel"])
        self.assertIn("--allow-dirty-shadow", details["game-feel"])
        self.assertIn("lacks the expected marker 'license: MIT'", details["audio-design"])
        self.assertIn("the installer would refuse this checkout", details["save-systems"])
        # The marker guard is not the dirty guard: the flag does not override it.
        forced = self.reconcile("--json", "--allow-dirty-shadow", manifest=manifest)
        forced_states = self.states(json.loads(forced.stdout), "galdris")
        self.assertEqual((forced_states["game-feel"], forced_states["audio-design"]),
                         ("blocked", "skipped"))

        # With the shipped manifest and the flag, all three are staged.
        result, report = self.execute("--allow-dirty-shadow")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({self.states(report, "galdris")[name] for name in names}, {"applied"})
        self.assertFalse(os.path.lexists(galdris / ".claude/skills/save-systems"))

        # The installer then fails for a reason nobody could plan for, so the run is undone.
        settings = galdris / ".claude/settings.json"
        settings.write_text("{ not json", encoding="utf-8")
        failed = self.install("--execute")
        self.assertEqual(failed.returncode, 1)
        self.assertIn("is not valid JSON", failed.stderr)
        restored = self.reconcile("--restore", report["run_id"])
        self.assertEqual(restored.returncode, 0, restored.stderr)
        settings.unlink()
        self.assertEqual(snapshot(self.workspace), before)

        # Second attempt: the installer finishes, and the run is still undone losslessly.
        result, report = self.execute("--allow-dirty-shadow")
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = self.install("--execute")
        self.assertEqual(installed.returncode, 0, installed.stderr)
        catalog_copy = ROOT / "plugins/vendor-gamedev-skills/skills/game-feel/SKILL.md"
        self.assertEqual((galdris / ".agents/skills/game-feel/SKILL.md").read_bytes(),
                         catalog_copy.read_bytes())
        self.assertTrue((galdris / ".cursor/skills/game-feel").is_symlink())
        restored = self.reconcile("--restore", report["run_id"])
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(placements(), original)
        self.assertEqual((galdris / ".agents/skills/game-feel/SKILL.md").read_text(), edited)
        self.assertFalse((galdris / BACKUP_ROOT).exists())
        unknown = self.reconcile("--restore", report["run_id"])
        self.assertEqual(unknown.returncode, 2)

    def test_adopt_to_catalog_followed_by_install_client_workspace_converges_cleanly(self):
        android = self.checkout("caliber-android", "infiquetra/caliber-android")
        for name in ("agp-9-upgrade", "wear-compose-m3", "kotlin-tooling-agp9-migration"):
            self.shadow(android, name)
        custom = self.skill(android, "agents", "team-style")
        lab = self.checkout("ai-research-lab", "infiquetra/ai-research-lab")
        for name in ("mujoco-python", "rerun-docs", "cmake"):
            self.skill(lab, "agents", name)
            self.skill(lab, "claude", name)
        engine = self.checkout("ai-native-engine", "infiquetra/ai-native-engine")
        for name in ("game-feel", "asset-foundry"):
            self.skill(engine, "cursor", name)
        (engine / ".cursor/skills/NOTICE.md").write_text("Notice.\n", encoding="utf-8")
        circuit = self.checkout("sovereign-circuit", "infiquetra/sovereign-circuit")
        for name in ("unity-input-system", "steam-publish"):
            self.shadow(circuit, name)
        (circuit / ".agents/skills/LICENSE").write_text("License.\n", encoding="utf-8")
        self.checkout("campps-web-app", "infiquetra/campps-web-app")
        self.commit(android, lab, engine, circuit)
        before = snapshot(self.workspace)

        refused = self.install()
        self.assertEqual(refused.returncode, 1)
        self.assertIn("refusing to replace", refused.stderr)
        dry_run = self.reconcile()
        self.assertEqual(dry_run.returncode, 0, dry_run.stderr)
        self.assertEqual(snapshot(self.workspace), before)
        self.assertEqual(self.reconcile("--check").returncode, 1)

        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.states(document, "caliber-android")["wear-compose-m3"], "applied")
        self.assertEqual(sorted(document["absent"]),
                         sorted(set(CENSUS_PAIRS) - {"caliber-android", "ai-research-lab",
                                                     "ai-native-engine", "sovereign-circuit"}))
        staged = (android / BACKUP_ROOT / document["run_id"]
                  / "payload/.agents/skills/wear-compose-m3/SKILL.md")
        self.assertEqual(staged.read_text(encoding="utf-8"), skill_text("wear-compose-m3"))
        self.assertEqual(self.reconcile("--check").returncode, 0)

        installed = self.install("--execute")
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(self.install("--check").returncode, 0)
        check = self.reconcile("--check")
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("adopt-to-catalog wear-compose-m3: done (the catalog copy from "
                      "vendor-android is installed)", check.stdout)
        self.assertIn("unlisted native-cockpit-perf: installed from the catalog", check.stdout)
        self.assertIn("unlisted team-style: not in the manifest; left untouched", check.stdout)

        adopted = ((android, "vendor-android", "agp-9-upgrade"),
                   (android, "vendor-android", "wear-compose-m3"),
                   (lab, "vendor-deepmind-mujoco", "mujoco-python"),
                   (engine, "vendor-gamedev-skills", "game-feel"),
                   (circuit, "vendor-gamedev-skills", "unity-input-system"))
        for checkout, package, name in adopted:
            source = ROOT / "plugins" / package / "skills" / name / "SKILL.md"
            copied = checkout / ".agents/skills" / name / "SKILL.md"
            self.assertEqual(copied.read_bytes(), source.read_bytes(), copied)
            self.assert_canonical_links(checkout, name)
        self.assert_canonical_links(engine, "asset-foundry")
        self.assertEqual((engine / ".agents/skills/asset-foundry/SKILL.md").read_text(),
                         skill_text("asset-foundry"))
        for path in (android / ".agents/skills/kotlin-tooling-agp9-migration",
                     android / ".claude/skills/kotlin-tooling-agp9-migration",
                     lab / ".agents/skills/cmake", lab / ".claude/skills/cmake"):
            self.assertFalse(os.path.lexists(path), path)
        # Preserved and unknown paths hold the bytes they started with.
        after = snapshot(self.workspace)
        for relative in ("caliber-android/.agents/skills/team-style/SKILL.md",
                         "ai-research-lab/.agents/skills/rerun-docs/SKILL.md",
                         "ai-research-lab/.claude/skills/rerun-docs/SKILL.md",
                         "ai-native-engine/.cursor/skills/NOTICE.md",
                         "sovereign-circuit/.agents/skills/steam-publish/SKILL.md",
                         "sovereign-circuit/.claude/skills/steam-publish",
                         "sovereign-circuit/.agents/skills/LICENSE"):
            self.assertEqual(after[relative], before[relative], relative)
        self.assertTrue(custom.is_dir())

        again, document = self.execute()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIsNone(document["run_id"])
        self.assertEqual(snapshot(self.workspace), after)

    def test_a_linked_skills_directory_is_refused_even_when_nothing_there_would_change(self):
        home_lab = self.checkout("home-lab", "infiquetra/home-lab")
        (self.outside / "matrix-runs").mkdir()
        (self.outside / "matrix-runs/SKILL.md").write_text(skill_text("matrix-runs"))
        (home_lab / ".claude").mkdir()
        os.symlink(self.outside, home_lab / ".claude/skills")
        before = snapshot(self.scratch)
        for mode in ((), ("--check",), ("--execute",)):
            with self.subTest(mode=mode):
                result = self.reconcile(*mode)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("is a symlink", result.stderr)
                self.assertEqual(snapshot(self.scratch), before)


    def test_a_declared_skill_document_that_is_a_link_refuses_the_whole_run(self):
        arcade = self.workspace / "personal_arcade"
        arcade.mkdir()
        self.skill(arcade, "agents", "puzzle")
        linked = arcade / ".agents/skills/unreal-niagara"
        linked.mkdir()
        (self.outside / "SKILL.md").write_text(skill_text("unreal-niagara"), encoding="utf-8")
        os.symlink(self.outside / "SKILL.md", linked / "SKILL.md")
        before = snapshot(self.scratch)
        for mode in ((), ("--check",), ("--execute",), ("--execute", "--allow-dirty-shadow")):
            with self.subTest(mode=mode):
                result = self.reconcile(*mode)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("is a symlink", result.stderr)
                self.assertEqual(snapshot(self.scratch), before)

    def test_untracked_files_count_as_dirty_even_when_git_is_told_to_hide_them(self):
        android = self.checkout("caliber-android", "infiquetra/caliber-android")
        shadow = self.shadow(android, "kotlin-tooling-agp9-migration")
        self.commit(android)
        subprocess.run(["git", "-C", str(android), "config", "status.showUntrackedFiles", "no"],
                       check=True)
        (shadow / "draft.md").write_text("An untracked draft.\n", encoding="utf-8")
        hidden = subprocess.run(["git", "-C", str(android), "status", "--porcelain"],
                                capture_output=True, text=True, check=True)
        self.assertEqual(hidden.stdout, "")
        before = snapshot(self.workspace)

        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.states(document, "caliber-android"),
                         {"agp-9-upgrade": "done", "wear-compose-m3": "done",
                          "kotlin-tooling-agp9-migration": "skipped"})
        self.assertEqual(snapshot(self.workspace), before)
        self.assertIn("draft.md", self.reconcile().stderr)

        result, document = self.execute("--allow-dirty-shadow")
        self.assertEqual(result.returncode, 0, result.stderr)
        staged = (android / BACKUP_ROOT / document["run_id"]
                  / "payload/.agents/skills/kotlin-tooling-agp9-migration/draft.md")
        self.assertEqual(staged.read_text(encoding="utf-8"), "An untracked draft.\n")

    def test_a_first_party_repair_never_moves_or_replaces_a_dirty_placement(self):
        engine = self.checkout("ai-native-engine", "infiquetra/ai-native-engine")
        foundry = self.skill(engine, "cursor", "asset-foundry")
        console = self.checkout("infiquetra-herdr-console", "infiquetra/infiquetra-herdr-console")
        self.skill(console, "agents", "herdr-visual-qa")
        self.skill(console, "agents", "herdr-gpui-charts")
        talaria = self.checkout("talaria", "infiquetra/talaria")
        self.skill(talaria, "agents", "tui-design")
        self.commit(engine, console, talaria)
        # A relocation source with an uncommitted file, an identical duplicate nobody
        # committed, and a link nobody committed. Each would be moved or replaced.
        (foundry / "notes.md").write_text("Local notes.\n", encoding="utf-8")
        self.skill(console, "claude", "herdr-visual-qa")
        self.link(console, "claude", "herdr-gpui-charts",
                  target=str(console / ".agents/skills/herdr-gpui-charts"))
        # An in-place copy that is dirty only gains links, so it is not held back.
        (talaria / ".agents/skills/tui-design/notes.md").write_text("Local.\n", encoding="utf-8")
        before = snapshot(self.workspace)

        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.states(document, "ai-native-engine")["asset-foundry"], "skipped")
        console_states = self.states(document, "infiquetra-herdr-console")
        self.assertEqual((console_states["herdr-visual-qa"], console_states["herdr-gpui-charts"]),
                         ("skipped", "skipped"))
        self.assertEqual(self.states(document, "talaria")["tui-design"], "applied")
        after = snapshot(self.workspace)
        for relative, recorded in before.items():
            if relative.startswith(("ai-native-engine/", "infiquetra-herdr-console/")):
                self.assertEqual(after[relative], recorded, relative)
        self.assertFalse((engine / ".agents").exists())
        self.assertFalse((console / BACKUP_ROOT).exists())
        self.assert_canonical_links(talaria, "tui-design")

        result, document = self.execute("--allow-dirty-shadow")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((engine / ".agents/skills/asset-foundry/notes.md").read_text(),
                         "Local notes.\n")
        for name in ("herdr-visual-qa", "herdr-gpui-charts"):
            self.assert_canonical_links(console, name)

    def test_no_adoption_is_staged_while_any_installer_destination_is_occupied(self):
        galdris = self.checkout("galdris", "infiquetra/galdris")
        for name in ("game-feel", "audio-design"):
            self.shadow(galdris, name)
        self.shadow(galdris, "touch-gesture-input")
        self.commit(galdris)

        def blocked(label, expected):
            with self.subTest(label):
                before = snapshot(self.workspace)
                result, document = self.execute("--allow-dirty-shadow")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIsNone(document["run_id"])
                states = self.states(document, "galdris")
                self.assertEqual((states["game-feel"], states["audio-design"]),
                                 ("blocked", "blocked"))
                detail = next(e["detail"] for e in document["checkouts"][0]["entries"]
                              if e["skill"] == "game-feel")
                self.assertIn(expected, detail)
                # The first-party repair is not an adoption, so it still ran; nothing else did.
                self.assertEqual(states["touch-gesture-input"], "done")
                self.assertEqual(snapshot(self.workspace), before)
                self.assertEqual(self.install().returncode, 1)

        # Let the link repair run once so later runs change nothing but adoptions.
        collision = self.skill(galdris, "cursor", "playwright-cli")
        first, document = self.execute()
        self.assertEqual(first.returncode, 1, first.stderr)
        self.assert_canonical_links(galdris, "touch-gesture-input")
        self.assertTrue((galdris / ".agents/skills/game-feel/SKILL.md").is_file())

        blocked("an unrelated directory under a catalog skill's name",
                ".cursor/skills/playwright-cli is occupied")
        (collision / "SKILL.md").unlink()
        collision.rmdir()

        foreign = self.link(galdris, "claude", "swiftui-expert-skill", target="../../docs")
        blocked("a foreign link under a catalog skill's name",
                ".claude/skills/swiftui-expert-skill is occupied")
        foreign.unlink()

        unmanaged = self.skill(galdris, "agents", "frontend-design")
        blocked("an unmanaged copy of a catalog skill the manifest does not list",
                ".agents/skills/frontend-design holds a copy the installer will not replace")
        (unmanaged / "SKILL.md").unlink()
        unmanaged.rmdir()

        settings = galdris / ".claude/settings.json"
        settings.write_text("{ not json", encoding="utf-8")
        blocked("settings the installer cannot read", "is not valid JSON")
        settings.unlink()

        result, document = self.execute("--allow-dirty-shadow")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.states(document, "galdris")["game-feel"], "applied")
        installed = self.install("--execute")
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(self.reconcile("--check").returncode, 0)

    def test_an_empty_workspace_skips_every_absent_checkout_and_exits_zero(self):
        (self.workspace / "notes.txt").write_text("not a checkout\n", encoding="utf-8")
        self.checkout("unrelated", "infiquetra/unrelated")
        before = snapshot(self.workspace)
        for mode in ((), ("--check",), ("--execute",)):
            with self.subTest(mode=mode):
                result = self.reconcile(*mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("absent: personal_arcade: no directory named personal_arcade in "
                              "this workspace; skipped", result.stdout)
                self.assertIn("absent: home-lab: no checkout with origin infiquetra/home-lab in "
                              "this workspace; skipped", result.stdout)
                self.assertEqual(result.stdout.count("absent: "), 12)
                self.assertEqual(snapshot(self.workspace), before)

    def test_a_checkout_is_matched_by_origin_not_by_directory_name(self):
        impostor = self.checkout("caliber-android", "someone/caliber-android")
        self.shadow(impostor, "kotlin-tooling-agp9-migration")
        renamed = self.checkout("android-second-clone", "Infiquetra/Caliber-Android")
        self.shadow(renamed, "kotlin-tooling-agp9-migration")
        no_origin = self.checkout("ai-research-lab")
        self.shadow(no_origin, "cmake")
        self.commit(impostor, renamed, no_origin)
        result = self.reconcile("--execute")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("absent: ai-research-lab: no checkout with origin", result.stdout)
        self.assertTrue((no_origin / ".agents/skills/cmake").is_dir())
        self.assertTrue((impostor / ".agents/skills/kotlin-tooling-agp9-migration").is_dir())
        self.assertFalse((renamed / ".agents/skills/kotlin-tooling-agp9-migration").exists())

    def test_an_adoption_the_catalog_cannot_replace_is_blocked_and_left_in_place(self):
        android = self.checkout("caliber-android", "infiquetra/caliber-android")
        self.shadow(android, "wear-compose-m3")
        self.commit(android)
        catalog = self.scratch / "catalog"
        (catalog / "plugins/other").mkdir(parents=True)
        (catalog / "plugins/other/plugin.json").write_text('{"name": "other"}\n')
        before = snapshot(self.workspace)
        result = subprocess.run(
            [sys.executable, str(RECONCILER), "--workspace", str(self.workspace),
             "--catalog", str(catalog), "--execute"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("has no package vendor-android", result.stderr)
        self.assertEqual(snapshot(self.workspace), before)


class RestoreTest(WorkspaceCase):
    def plan(self, checkout, key):
        manifest = reconciler.load_manifest(MANIFEST)
        repository = next(r for r in manifest.repositories if r.key == key)
        return reconciler.plan_checkout(checkout, repository, reconciler.checkout_slug(checkout),
                                        manifest, reconciler.load_catalog(ROOT),
                                        reconciler.Options())


    def test_a_run_interrupted_between_steps_is_restored_from_its_journal(self):
        android = self.checkout("caliber-android", "infiquetra/caliber-android")
        for name in ("agp-9-upgrade", "wear-compose-m3", "kotlin-tooling-agp9-migration"):
            self.shadow(android, name)
        self.commit(android)
        before = snapshot(self.workspace)
        plan = self.plan(android, "caliber-android")
        # In manifest order: an adoption (move, remove link, expect nothing), the purge
        # (move, remove link), and the second adoption.
        adoption = ["stage", "unlink", "note-absent"]
        self.assertEqual([step["op"] for step in plan.operations()],
                         [*adoption, "stage", "unlink", *adoption])
        run_id = reconciler.new_run_id()
        run_directory, document = reconciler.open_backup(android, run_id, plan)
        for record in document["operations"][:4]:
            reconciler.apply_journaled(android, run_directory, document, record)
        self.assertNotEqual(snapshot(self.workspace), before)
        journal = json.loads((run_directory / "backup-manifest.json").read_text())
        self.assertEqual(journal["status"], "staged")
        self.assertEqual([step["state"] for step in journal["operations"]],
                         ["applied"] * 4 + ["pending"] * 4)

        restored = self.reconcile("--restore", run_id)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(snapshot(self.workspace), before)

    def test_restore_does_not_reverse_steps_that_never_ran(self):
        engine = self.checkout("ai-native-engine", "infiquetra/ai-native-engine")
        self.skill(engine, "cursor", "asset-foundry")
        self.commit(engine)
        before = snapshot(self.workspace)
        plan = self.plan(engine, "ai-native-engine")
        kinds = [step["op"] for step in plan.operations()]
        self.assertEqual(kinds, ["mkdir", "mkdir", "relocate", "mkdir", "mkdir", "link", "link"])
        for applied in (0, 2, 3, 5, 6):
            with self.subTest(applied=applied):
                run_id = reconciler.new_run_id()
                run_directory, document = reconciler.open_backup(engine, run_id, plan)
                for record in document["operations"][:applied]:
                    reconciler.apply_journaled(engine, run_directory, document, record)
                # The next step was journaled as started, then the process died.
                document["operations"][applied]["state"] = "started"
                (run_directory / "backup-manifest.json").write_text(json.dumps(document))
                restored = self.reconcile("--restore", run_id)
                self.assertEqual(restored.returncode, 0, restored.stderr)
                self.assertEqual(snapshot(self.workspace), before)

    def test_a_step_refuses_a_directory_that_changed_after_the_plan_was_made(self):
        android = self.checkout("caliber-android", "infiquetra/caliber-android")
        document = self.shadow(android, "kotlin-tooling-agp9-migration") / "SKILL.md"
        self.commit(android)
        plan = self.plan(android, "caliber-android")
        stage = plan.operations()[0]
        self.assertEqual(stage["op"], "stage")
        run_directory, _ = reconciler.open_backup(android, reconciler.new_run_id(), plan)
        document.write_text(skill_text("kotlin-tooling-agp9-migration", "Edited since.\n"))
        with self.assertRaisesRegex(reconciler.StepError, "changed after the plan was made"):
            reconciler.apply_step(android, run_directory, stage)
        self.assertIn("Edited since.", document.read_text())
        self.assertFalse((run_directory / stage["payload"]).exists())

    def test_restore_keeps_the_backup_when_the_original_path_holds_something_else(self):
        arcade = self.workspace / "personal_arcade"
        arcade.mkdir()
        self.skill(arcade, "agents", "puzzle")
        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        run_id = document["run_id"]
        replacement = self.skill(arcade, "agents", "puzzle", body="Written after the purge.\n")
        payload = arcade / BACKUP_ROOT / run_id / "payload/.agents/skills/puzzle/SKILL.md"

        conflicted = self.reconcile("--restore", run_id)
        self.assertEqual(conflicted.returncode, 1)
        self.assertIn("neither the original nor the catalog copy", conflicted.stderr)
        self.assertEqual(payload.read_text(encoding="utf-8"), skill_text("puzzle"))
        self.assertIn("Written after the purge.", (replacement / "SKILL.md").read_text())

        payload.write_text("tampered\n", encoding="utf-8")
        (replacement / "SKILL.md").unlink()
        replacement.rmdir()
        changed = self.reconcile("--restore", run_id)
        self.assertEqual(changed.returncode, 1)
        self.assertIn("no longer matches its recorded digest", changed.stderr)
        self.assertFalse((arcade / ".agents/skills/puzzle").exists())



    def test_restore_keeps_an_installed_copy_that_gained_local_files(self):
        android = self.checkout("caliber-android", "infiquetra/caliber-android")
        self.shadow(android, "wear-compose-m3")
        engine = self.checkout("ai-native-engine", "infiquetra/ai-native-engine")
        self.skill(engine, "cursor", "game-feel")
        self.commit(android, engine)
        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        run_id = document["run_id"]
        self.assertEqual(self.install("--execute").returncode, 0)
        # Running a bundled script leaves bytecode beside the installed copy.
        caches = [android / ".agents/skills/wear-compose-m3/__pycache__",
                  engine / ".agents/skills/game-feel/__pycache__"]
        for cache in caches:
            cache.mkdir()
            (cache / "local.pyc").write_bytes(b"local bytes")

        kept = self.reconcile("--restore", run_id)
        self.assertEqual(kept.returncode, 1, kept.stdout)
        self.assertIn("neither the original nor the catalog copy", kept.stderr)
        for cache in caches:
            self.assertEqual((cache / "local.pyc").read_bytes(), b"local bytes")
        # A path that was empty before the run keeps the changed copy and says so.
        self.assertIn("left .agents/skills/game-feel in place", kept.stdout)
        self.assertEqual((engine / ".cursor/skills/game-feel/SKILL.md").read_text(),
                         skill_text("game-feel"))
        payload = android / BACKUP_ROOT / run_id / "payload/.agents/skills/wear-compose-m3"
        self.assertEqual((payload / "SKILL.md").read_text(), skill_text("wear-compose-m3"))

        (caches[0] / "local.pyc").unlink()
        caches[0].rmdir()
        restored = self.reconcile("--restore", run_id)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual((android / ".agents/skills/wear-compose-m3/SKILL.md").read_text(),
                         skill_text("wear-compose-m3"))
        self.assertFalse((android / BACKUP_ROOT).exists())

    def test_restore_leaves_an_ignore_file_the_operator_wrote(self):
        arcade = self.workspace / "personal_arcade"
        arcade.mkdir()
        self.skill(arcade, "agents", "puzzle")
        ignore = arcade / BACKUP_ROOT / ".gitignore"
        ignore.parent.mkdir(parents=True)
        for text in ("# kept by the operator\n*\n", "*\n"):
            with self.subTest(text=text):
                ignore.write_text(text, encoding="utf-8")
                before = snapshot(self.workspace)
                result, document = self.execute()
                self.assertEqual(result.returncode, 0, result.stderr)
                journal = json.loads((arcade / BACKUP_ROOT / document["run_id"]
                                      / "backup-manifest.json").read_text())
                self.assertIs(journal["created_backup_ignore"], False)
                restored = self.reconcile("--restore", document["run_id"])
                self.assertEqual(restored.returncode, 0, restored.stderr)
                self.assertEqual(ignore.read_text(encoding="utf-8"), text)
                self.assertEqual(snapshot(self.workspace), before)
        # The file this run wrote is kept too once someone has edited it.
        ignore.unlink()
        result, document = self.execute()
        ignore.write_text("*\n!keep\n", encoding="utf-8")
        restored = self.reconcile("--restore", document["run_id"])
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(ignore.read_text(encoding="utf-8"), "*\n!keep\n")

    def test_restore_moves_a_relocated_skill_back_only_when_it_is_still_that_skill(self):
        engine = self.checkout("ai-native-engine", "infiquetra/ai-native-engine")
        self.skill(engine, "cursor", "asset-foundry")
        self.commit(engine)
        before = snapshot(self.workspace)
        canonical = engine / ".agents/skills/asset-foundry/SKILL.md"
        for label, text in (("other bytes", skill_text("asset-foundry", "Rewritten since.\n")),
                            ("another skill", skill_text("something-else"))):
            with self.subTest(label):
                result, document = self.execute()
                self.assertEqual(result.returncode, 0, result.stderr)
                canonical.write_text(text, encoding="utf-8")
                refused = self.reconcile("--restore", document["run_id"])
                self.assertEqual(refused.returncode, 1, refused.stdout)
                self.assertIn("is no longer the directory this run moved there", refused.stderr)
                self.assertEqual(canonical.read_text(encoding="utf-8"), text)
                self.assertFalse(os.path.lexists(engine / ".cursor/skills/asset-foundry"))
                journal = engine / BACKUP_ROOT / document["run_id"] / "backup-manifest.json"
                self.assertTrue(journal.is_file())
                # Putting the moved bytes back lets the same restore finish.
                canonical.write_text(skill_text("asset-foundry"), encoding="utf-8")
                restored = self.reconcile("--restore", document["run_id"])
                self.assertEqual(restored.returncode, 0, restored.stderr)
                self.assertEqual(snapshot(self.workspace), before)

    def test_restore_does_not_accept_another_directory_when_the_backup_is_missing(self):
        arcade = self.workspace / "personal_arcade"
        arcade.mkdir()
        self.skill(arcade, "agents", "puzzle")
        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        run_directory = arcade / BACKUP_ROOT / document["run_id"]
        payload = run_directory / "payload/.agents/skills/puzzle"
        (payload / "SKILL.md").unlink()
        payload.rmdir()
        other = self.skill(arcade, "agents", "puzzle", body="Some other copy.\n")

        refused = self.reconcile("--restore", document["run_id"])
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn("does not hold the original directory", refused.stderr)
        self.assertTrue((run_directory / "backup-manifest.json").is_file())
        self.assertIn("Some other copy.", (other / "SKILL.md").read_text())

        # The original bytes at the original path are accepted as already restored.
        (other / "SKILL.md").write_text(skill_text("puzzle"), encoding="utf-8")
        restored = self.reconcile("--restore", document["run_id"])
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertFalse((arcade / BACKUP_ROOT).exists())

    def test_restore_cleanup_never_follows_a_payload_directory_that_became_a_link(self):
        talaria = self.checkout("talaria", "infiquetra/talaria")
        self.shadow(talaria, "tui-design")
        self.commit(talaria)
        result, document = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        run_directory = talaria / BACKUP_ROOT / document["run_id"]
        self.assertFalse((run_directory / "payload").exists())
        victim = self.outside / "tree/empty"
        victim.mkdir(parents=True)
        os.symlink(self.outside / "tree", run_directory / "payload")

        refused = self.reconcile("--restore", document["run_id"])
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn("is a symlink", refused.stderr)
        self.assertTrue(victim.is_dir())
        self.assertTrue((run_directory / "backup-manifest.json").is_file())
        # Refused before any step was reversed: the link this run made is still there.
        self.assertTrue((talaria / ".cursor/skills/tui-design").is_symlink())

    def test_restore_refuses_a_run_id_or_journal_it_did_not_write(self):
        arcade = self.workspace / "personal_arcade"
        arcade.mkdir()
        self.skill(arcade, "agents", "puzzle")
        self.skill(arcade, "agents", "game-feel")
        self.skill(arcade, "agents", "team-notes")
        talaria = self.checkout("talaria", "infiquetra/talaria")
        self.skill(talaria, "agents", "tui-design")
        android = self.checkout("caliber-android", "infiquetra/caliber-android")
        self.skill(android, "agents", "wear-compose-m3")
        for run_id in ("../../outside", "latest", "20261205T000000Z-zzzzzzzz"):
            result = self.reconcile("--restore", run_id)
            self.assertEqual(result.returncode, 2, run_id)
            self.assertIn("is not a run id", result.stderr)
        run_id = "20261205T000000Z-0123abcd"
        missing = self.reconcile("--restore", run_id)
        self.assertEqual(missing.returncode, 2)
        self.assertIn("no checkout", missing.stderr)

        def journal(checkout, key, steps, **changes):
            run_directory = checkout / BACKUP_ROOT / run_id
            run_directory.mkdir(parents=True, exist_ok=True)
            document = {
                "schema": "infiquetra-reconcile-backup.v1", "run_id": run_id, "repo_key": key,
                "created_at": "2026-12-05T00:00:00Z", "status": "applied",
                "created_directories": [], "created_backup_ignore": False,
                "operations": steps, **changes,
            }
            (run_directory / "backup-manifest.json").write_text(json.dumps(document))
            return run_directory

        def refused(label, checkout, key, step=None, **changes):
            with self.subTest(label):
                run_directory = journal(checkout, key, [step] if step else [], **changes)
                before = snapshot(self.scratch)
                result = self.reconcile("--restore", run_id)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("cannot be replayed", result.stderr)
                self.assertEqual(snapshot(self.scratch), before)
                (run_directory / "backup-manifest.json").unlink()
                run_directory.rmdir()

        canonical = "../../.agents/skills"
        zero = "0" * 64
        purge = {"skill": "puzzle", "action": "purge", "state": "applied"}
        repair = {"skill": "tui-design", "action": "normalize-1p-symlinks", "state": "applied"}
        adopt = {"skill": "wear-compose-m3", "action": "adopt-to-catalog", "state": "applied",
                 "catalog_package": "vendor-android", "catalog_skill": "wear-compose-m3"}
        staged = {"op": "stage", "path": ".agents/skills/puzzle", "sha256": zero,
                  "payload": "payload/.agents/skills/puzzle"}
        arcade_cases = {
            "a purge that removes a link pointing out of the checkout":
                {**purge, "op": "unlink", "path": ".claude/skills/puzzle",
                 "target": str(self.outside)},
            "a purge that removes a link climbing out of the checkout":
                {**purge, "op": "unlink", "path": ".claude/skills/puzzle",
                 "target": "../../../outside"},
            "a purge that removes a link to some other directory":
                {**purge, "op": "unlink", "path": ".claude/skills/puzzle",
                 "target": "../../docs"},
            "a path outside the skill directories":
                {**purge, "op": "unlink", "path": "../outside/puzzle",
                 "target": f"{canonical}/puzzle"},
            "a payload outside the run directory": {**purge, **staged, "payload": "../../outside"},
            "a digest that is not one": {**purge, **staged, "sha256": "anything"},
            "a step kind that does not exist":
                {**purge, "op": "delete", "path": ".agents/skills/puzzle"},
            "a key the journal never carries": {**purge, **staged, "run": "anything"},
            "a step state that does not exist": {**purge, **staged, "state": "done"},
            "a step with no declared skill":
                {"op": "stage", "path": ".agents/skills/puzzle", "sha256": zero,
                 "payload": "payload/.agents/skills/puzzle", "state": "applied"},
            # Bound to the manifest: each of these is well formed and names a real path.
            "a skill the manifest does not list":
                {**staged, "skill": "team-notes", "action": "purge", "state": "applied",
                 "path": ".agents/skills/team-notes",
                 "payload": "payload/.agents/skills/team-notes"},
            "a preserved skill journaled as a purge":
                {**staged, "skill": "game-feel", "action": "purge", "state": "applied",
                 "path": ".agents/skills/game-feel",
                 "payload": "payload/.agents/skills/game-feel"},
            "a purge journaled as a link repair": {**purge, **staged,
                                                   "action": "normalize-1p-symlinks"},
            "a step under one skill that touches another":
                {**purge, **staged, "path": ".agents/skills/game-feel",
                 "payload": "payload/.agents/skills/game-feel"},
            "a purge that journals a link":
                {**purge, "op": "link", "path": ".claude/skills/puzzle",
                 "target": f"{canonical}/puzzle"},
            "a purge that carries a catalog mapping":
                {**purge, **staged, "catalog_package": "vendor-gamedev-skills",
                 "catalog_skill": "puzzle"},
        }
        for label, step in arcade_cases.items():
            refused(label, arcade, "personal_arcade", step)
        talaria_cases = {
            "a link repair that restores a link pointing out of the checkout":
                {**repair, "op": "unlink", "path": ".claude/skills/tui-design",
                 "target": str(self.outside)},
            "a link repair that restores a link climbing out of the checkout":
                {**repair, "op": "unlink", "path": ".claude/skills/tui-design",
                 "target": "../../../outside"},
            "a link that does not point at the canonical copy":
                {**repair, "op": "link", "path": ".claude/skills/tui-design",
                 "target": str(self.outside)},
            "a relocation to somewhere other than the canonical placement":
                {**repair, "op": "relocate", "path": ".cursor/skills/tui-design",
                 "target": ".claude/skills/tui-design", "sha256": zero,
                 "frontmatter_name": "tui-design"},
            "a relocation that records another frontmatter name":
                {**repair, "op": "relocate", "path": ".cursor/skills/tui-design",
                 "target": ".agents/skills/tui-design", "sha256": zero,
                 "frontmatter_name": "something-else"},
            "a link repair that stages the canonical copy":
                {**repair, "op": "stage", "path": ".agents/skills/tui-design", "sha256": zero,
                 "payload": "payload/.agents/skills/tui-design"},
            "a created directory outside the skill directories":
                {**repair, "op": "mkdir", "path": "../outside/made"},
        }
        for label, step in talaria_cases.items():
            refused(label, talaria, "talaria", step)
        android_cases = {
            "an adoption that names another catalog package":
                {**adopt, "op": "stage", "path": ".agents/skills/wear-compose-m3", "sha256": zero,
                 "payload": "payload/.agents/skills/wear-compose-m3",
                 "catalog_package": "vendor-gamedev-skills"},
            "an adoption with no catalog mapping":
                {"skill": "wear-compose-m3", "action": "adopt-to-catalog", "state": "applied",
                 "op": "note-absent", "path": ".cursor/skills/wear-compose-m3"},
        }
        for label, step in android_cases.items():
            refused(label, android, "caliber-android", step)
        refused("a journal written for another repository", arcade, "talaria")
        for change in ({"run_id": "20261205T000000Z-ffffffff"}, {"status": "finished"},
                       {"schema": "another-tool.v1"}, {"extra": True},
                       {"created_backup_ignore": "yes"}):
            refused(f"a journal with {change}", arcade, "personal_arcade", **change)
        # The same shape with nothing wrong in it is accepted, so the refusals above are
        # about the forged field and not the fixture.
        run_directory = journal(arcade, "personal_arcade",
                                [{**purge, **staged, "state": "pending"}])
        accepted = self.reconcile("--restore", run_id)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertFalse(run_directory.exists())
        self.assertTrue((arcade / ".agents/skills/puzzle/SKILL.md").is_file())


class EntrypointTest(unittest.TestCase):
    def test_help_runs_without_a_workspace(self):
        result = subprocess.run([sys.executable, str(RECONCILER), "--help"],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        for flag in ("--workspace", "--manifest", "--catalog", "--dry-run", "--execute",
                     "--check", "--restore", "--allow-dirty-shadow", "--json"):
            self.assertIn(flag, result.stdout)
        self.assertIn("/Users/operator/workspace/infiquetra", " ".join(result.stdout.split()))

    def test_modes_are_mutually_exclusive_and_the_workspace_must_exist(self):
        with tempfile.TemporaryDirectory() as scratch:
            both = subprocess.run(
                [sys.executable, str(RECONCILER), "--workspace", scratch, "--execute", "--check"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(both.returncode, 2)
            missing = subprocess.run(
                [sys.executable, str(RECONCILER), "--workspace", str(Path(scratch) / "absent")],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(missing.returncode, 2)
            self.assertIn("is not a directory", missing.stderr)


if __name__ == "__main__":
    unittest.main()
