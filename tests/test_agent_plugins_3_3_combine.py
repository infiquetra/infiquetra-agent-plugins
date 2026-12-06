"""Agent Plugins 3.3 assembled: the reconciler, the installer, and all nine harnesses.

One scratch workspace holds a fixture for every repository and skill pair the
2026-12-05 census recorded, two more checkouts the census did not audit, and a
skill nobody declared. The reconciler and the workspace installer run over it in
the order an operator would run them. The eight client adapters are then planned
under an empty home directory, and the Gemini Desktop bundle is compiled.

Nothing here reads or writes outside the scratch directory.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_repo  # noqa: E402
import port_config  # noqa: E402

RECONCILER = ROOT / "scripts/reconcile_workspace_skills.py"
INSTALLER = ROOT / "scripts/install_client.py"
GEMINI_COMPILER = ROOT / "scripts/build_gemini_desktop_skills.py"
LICENSE_ISOLATION = ROOT / "scripts/ci/check_vendor_license_isolation.py"
MIGRATIONS = ROOT / "schemas/shadow-skill-migrations.json"
HARNESSES = ROOT / "schemas/harness-installation.json"
MARKETPLACE = "infiquetra-agent-plugins"
BACKUP_ROOT = ".agents/.reconcile-backup"
HARNESS_DIRECTORIES = ("agents", "claude", "cursor")

CENSUS_CHECKOUTS = (
    "caliber-android", "ai-research-lab", "home-lab", "infiquetra-company",
    "infiquetra-herdr-console", "mimir", "talaria", "sovereign-circuit",
    "sovereign-circuit-context-library", "ai-native-engine", "galdris", "personal_arcade",
)
# Checkouts the census did not audit. The installer serves them; the reconciler ignores them.
EXTRA_CHECKOUTS = ("campps-payments", "campps-web-app")
GRAFANA_STUBS = ("grafana-core", "grafana-lgtm", "grafana-datasources", "grafana-plugins")
CUSTOM_SKILL = "my-custom-skill"
SENTINEL = "operator-notes.txt"
SENTINEL_BYTES = b"Local dashboards.\r\nPreserve these exact bytes.\r\n"
CLIENTS = ("claude", "codex", "cursor", "grok", "opencode", "muse", "agy", "hermes")
# The kind of plan line that places or registers this catalog on each client. A note,
# a skip, or a not-applicable line is not one of these.
PLACING_ACTION = {
    "claude": "command", "codex": "command", "cursor": "command", "grok": "command",
    "muse": "command", "agy": "command", "opencode": "symlink", "hermes": "symlink",
}
# The sixteen packages Agent Plugins 3.3 added: four in #415 and twelve in #416.
WAVE_3_PACKAGES = (
    "vendor-android", "vendor-apple-swift", "vendor-apple-app-intents",
    "mobile-garmin-connectiq",
    "vendor-aws-iam", "vendor-vercel-react", "vendor-playwright-cli", "vendor-stripe",
    "vendor-impeccable", "vendor-trailofbits", "vendor-deepmind-mujoco", "vendor-hf-ml",
    "vendor-grafana", "vendor-bevy", "vendor-blender-kiln", "vendor-gamedev-skills",
)
PACKAGES_BEFORE_3_3 = 17
GLOBAL_LISTING_CHARS = 1800
GEMINI_MAX_ENABLED_CHARS = 8000
GEMINI_MAX_SKILL_LINES = 350

COPY, LINK = "copy", "link"
# How the census found each checkout's hand-made skills laid out: a real directory
# (or file) in one harness, and in some checkouts a link or second copy in another.
LAYOUTS = {
    "caliber-android": {"agents": COPY, "claude": LINK},
    "ai-research-lab": {"agents": COPY, "claude": COPY},
    "home-lab": {"agents": COPY, "claude": LINK},
    "infiquetra-company": {"agents": COPY},
    "infiquetra-herdr-console": {"agents": COPY, "claude": LINK},
    "mimir": {"agents": COPY, "claude": LINK, "cursor": LINK},
    "talaria": {"agents": COPY, "claude": LINK},
    "sovereign-circuit": {"agents": COPY, "claude": LINK},
    "sovereign-circuit-context-library": {"agents": COPY, "claude": LINK},
    "ai-native-engine": {"cursor": COPY},
    "galdris": {"agents": COPY, "claude": LINK},
    "personal_arcade": {"agents": COPY},
}
LAYOUT_EXCEPTIONS = {
    ("home-lab", "ansible-deploy-commands"): {"claude": COPY},
    ("home-lab", "matrix-runs"): {"claude": COPY},
    ("sovereign-circuit", "typesafe-ai"): {"claude": COPY},
}


def skill_text(name):
    return f"---\nname: {name}\ndescription: Hand-made copy of {name}.\n---\n\n# {name}\n\nLocal.\n"


def relative_link(name):
    return f"../../.agents/skills/{name}"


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


def catalog_packages():
    return [plugin.name for plugin in check_repo.plugin_directories(ROOT)]


def repo_scoped_packages():
    return [name for name in catalog_packages()
            if port_config.package_installation_scope(ROOT, name) == "repo"]


def catalog_skills(package):
    skills = ROOT / "plugins" / package / "skills"
    return sorted(path.name for path in skills.iterdir() if path.is_dir())


def packages_targeting(slug):
    return [name for name in repo_scoped_packages()
            if slug in port_config.package_target_repos(ROOT, name)]


def description(document):
    return check_repo.read_frontmatter(document.read_text(encoding="utf-8"))["description"]


def clean_environment(home):
    """The caller's environment without its Git state, and with a scratch home.

    A caller can export GIT_DIR, GIT_INDEX_FILE, or GIT_WORK_TREE, as Git does for a
    hook. A fixture ``git add`` would then stage into the caller's index. Nothing here
    may read the caller's Git configuration either.
    """
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(Path(home) / ".config"),
               GIT_CONFIG_NOSYSTEM="1")
    return env


def run(*command, env):
    return subprocess.run([sys.executable, *map(str, command)], capture_output=True, text=True,
                          check=False, env=env)


class AssembledCombineTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.workspace = self.scratch / "workspace"
        self.workspace.mkdir()
        self.git_home = self.scratch / "git-home"
        self.git_home.mkdir()
        manifest = json.loads(MIGRATIONS.read_text(encoding="utf-8"))
        self.entries = manifest["entries"]
        self.slugs = {repository["repo_key"]: repository.get("repo_slug")
                      for repository in manifest["repositories"]}
        self.slugs.update({name: f"infiquetra/{name}" for name in EXTRA_CHECKOUTS})
        # Names that must still sit in each harness directory after the whole cycle.
        self.local = {name: {harness: set() for harness in HARNESS_DIRECTORIES}
                      for name in self.slugs}
        # Workspace-relative paths nothing may change: preserved, manual-review, undeclared.
        self.protected = []

    # --- fixtures ---------------------------------------------------------------------

    def environment(self):
        return clean_environment(self.git_home)

    def git(self, checkout, *arguments):
        subprocess.run(["git", "-C", str(checkout), "-c", "init.defaultBranch=main",
                        *map(str, arguments)], check=True, capture_output=True,
                       env=self.environment())

    def placement(self, key, harness, name):
        return self.workspace / key / f".{harness}" / "skills" / name

    def keep(self, key, harness, name, *, protected):
        self.local[key][harness].add(name)
        if protected:
            self.protected.append(f"{key}/.{harness}/skills/{name}")

    def seed_checkout(self, key):
        checkout = self.workspace / key
        checkout.mkdir()
        if self.slugs[key] is None:
            return  # personal_arcade has no origin; it is matched by directory name
        self.git(checkout, "init", "-q")
        self.git(checkout, "remote", "add", "origin",
                 f"https://github.com/{self.slugs[key]}.git")

    def seed_entry(self, entry):
        key, name, action = entry["repo_key"], entry["skill_name"], entry["action"]
        is_file = action == "preserve" and entry["expected_frontmatter_name"] is None
        untouched = action in ("preserve", "report-manual-review")
        for harness, kind in LAYOUT_EXCEPTIONS.get((key, name), LAYOUTS[key]).items():
            path = self.placement(key, harness, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            if is_file:
                if kind == LINK:
                    continue  # the census found license and notice files in one place only
                path.write_text("Fixture license text.\n", encoding="utf-8")
            elif kind == LINK:
                os.symlink(relative_link(name), path)
            elif action == "report-manual-review":
                # A container of nested skills with no skill document of its own.
                (path / "dashboards").mkdir(parents=True)
                (path / "dashboards/SKILL.md").write_text(skill_text("dashboards"),
                                                          encoding="utf-8")
                (path / SENTINEL).write_bytes(SENTINEL_BYTES)
            else:
                path.mkdir()
                (path / "SKILL.md").write_text(skill_text(entry["expected_frontmatter_name"]),
                                               encoding="utf-8")
            if untouched:
                self.keep(key, harness, name, protected=True)
        if action == "normalize-1p-symlinks":
            for harness in HARNESS_DIRECTORIES:
                self.keep(key, harness, name, protected=False)

    def seed_custom_skill(self):
        """A skill no manifest and no catalog package names, in two kinds of checkout."""
        copy = self.placement("talaria", "agents", CUSTOM_SKILL)
        copy.mkdir(parents=True)
        (copy / "SKILL.md").write_bytes(SENTINEL_BYTES)
        os.symlink(relative_link(CUSTOM_SKILL), self.placement("talaria", "claude", CUSTOM_SKILL))
        self.keep("talaria", "agents", CUSTOM_SKILL, protected=True)
        self.keep("talaria", "claude", CUSTOM_SKILL, protected=True)
        other = self.placement("campps-web-app", "cursor", CUSTOM_SKILL)
        other.mkdir(parents=True)
        (other / "SKILL.md").write_bytes(SENTINEL_BYTES)
        self.keep("campps-web-app", "cursor", CUSTOM_SKILL, protected=True)

    def seed_workspace(self):
        for key in self.slugs:
            self.seed_checkout(key)
        for entry in self.entries:
            self.seed_entry(entry)
        self.seed_custom_skill()
        for key, slug in self.slugs.items():
            if slug is None:
                continue
            checkout = self.workspace / key
            self.git(checkout, "add", "-A")
            self.git(checkout, "-c", "user.name=Fixture",
                     "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                     "commit", "-q", "--no-verify", "--allow-empty", "-m", "fixture")

    # --- commands ---------------------------------------------------------------------

    def reconcile(self, *arguments):
        return run(RECONCILER, "--workspace", self.workspace, "--catalog", ROOT, *arguments,
                   env=self.environment())

    def install(self, *arguments):
        return run(INSTALLER, "--catalog", ROOT, "--workspace", self.workspace, *arguments,
                   env=self.environment())

    def protected_view(self):
        """The slice of the workspace that no step may change."""
        found = snapshot(self.workspace)
        return {path: state for path, state in found.items()
                if any(path == kept or path.startswith(kept + "/") for kept in self.protected)}

    def names(self, key, harness):
        directory = self.workspace / key / f".{harness}" / "skills"
        return sorted(path.name for path in directory.iterdir()) if directory.is_dir() else []

    def by_action(self, action):
        return [entry for entry in self.entries if entry["action"] == action]

    # --- the caller's Git state ---------------------------------------------------------

    def test_fixture_git_commands_never_touch_the_callers_index_or_configuration(self):
        caller = self.scratch / "caller"
        caller.mkdir()
        self.git(caller, "init", "-q")
        (caller / "release-notes.txt").write_text("Staged by the caller.\n", encoding="utf-8")
        self.git(caller, "add", "release-notes.txt")
        index = caller / ".git/index"
        staged = index.read_bytes()
        # A configuration file that would break every commit if Git read it.
        hostile = self.scratch / "hostile.gitconfig"
        hostile.write_text("[core]\n\thooksPath = /nonexistent\n[commit]\n\tgpgsign = true\n"
                           "[user]\n\tsigningkey = nobody\n", encoding="utf-8")
        exported = {
            "GIT_DIR": str(caller / ".git"), "GIT_WORK_TREE": str(caller),
            "GIT_INDEX_FILE": str(index), "GIT_COMMON_DIR": str(caller / ".git"),
            "GIT_OBJECT_DIRECTORY": str(caller / ".git/objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(caller / ".git/objects"),
            "GIT_CONFIG_GLOBAL": str(hostile), "GIT_PREFIX": "tests/",
        }
        with mock.patch.dict(os.environ, exported):
            self.assertFalse([name for name in self.environment()
                              if name.startswith("GIT_") and name != "GIT_CONFIG_NOSYSTEM"])
            self.assertEqual(self.environment()["HOME"], str(self.git_home))
            self.seed_workspace()
            dry_run = self.reconcile("--dry-run")
        self.assertEqual(dry_run.returncode, 0, dry_run.stdout + dry_run.stderr)
        self.assertEqual(index.read_bytes(), staged)
        self.assertEqual(sorted(path.name for path in caller.iterdir()),
                         [".git", "release-notes.txt"])
        # Each fixture checkout committed into its own repository instead.
        for key, slug in self.slugs.items():
            if slug is not None:
                self.assertTrue((self.workspace / key / ".git/index").is_file(), key)
                self.git(self.workspace / key, "rev-parse", "--verify", "-q", "HEAD")

    # --- the assembled cycle ----------------------------------------------------------

    def test_assembled_nine_harness_combine_all_12_census_repos_8_clients_and_gemini_desktop(
        self,
    ):
        self.assertCountEqual([key for key in self.slugs if key not in EXTRA_CHECKOUTS],
                              CENSUS_CHECKOUTS)
        self.assertCountEqual(
            [entry["skill_name"] for entry in self.by_action("report-manual-review")],
            GRAFANA_STUBS,
        )
        self.seed_workspace()
        baseline = snapshot(self.workspace)
        kept = self.protected_view()
        # Every undeclared, preserved, and manual-review placement is in the protected slice.
        self.assertIn(f"home-lab/.agents/skills/grafana-core/{SENTINEL}", kept)
        self.assertIn(f"talaria/.agents/skills/{CUSTOM_SKILL}/SKILL.md", kept)
        self.assertIn(f"campps-web-app/.cursor/skills/{CUSTOM_SKILL}/SKILL.md", kept)

        with self.subTest("the reconciler's dry run changes nothing"):
            result = self.reconcile("--dry-run")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(snapshot(self.workspace), baseline)
            self.assertIn(f"unlisted {CUSTOM_SKILL}: not in the manifest; left untouched",
                          result.stdout)

        result = self.reconcile("--execute", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        run_id = json.loads(result.stdout)["run_id"]
        self.assert_reconciled(run_id)
        self.assertEqual(self.protected_view(), kept)

        # No --package: the installer serves every checkout from the whole catalog.
        self.assertGreaterEqual(len(catalog_packages()),
                                PACKAGES_BEFORE_3_3 + len(WAVE_3_PACKAGES))
        for step in (self.install("--execute"), self.install("--check"),
                     self.reconcile("--check")):
            self.assertEqual(step.returncode, 0, (step.args[1:], step.stdout, step.stderr))
        self.assert_installed()
        self.assertEqual(self.protected_view(), kept)

        self.assert_eight_clients_plan_cleanly()
        self.assert_gemini_desktop_bundle()

    def assert_reconciled(self, run_id):
        """After ``--execute``: shadows staged, first-party skills canonical, no installs yet."""
        for entry in self.by_action("purge") + self.by_action("adopt-to-catalog"):
            key, name = entry["repo_key"], entry["skill_name"]
            with self.subTest("staged", repository=key, skill=name):
                for harness in HARNESS_DIRECTORIES:
                    path = self.placement(key, harness, name)
                    self.assertFalse(path.exists() or path.is_symlink(), path)
                payload = self.workspace / key / BACKUP_ROOT / run_id / "payload"
                staged = list(payload.rglob(f"{name}/SKILL.md"))
                self.assertTrue(staged, f"no staged copy of {name} under {payload}")
                for document in staged:
                    self.assertEqual(document.read_text(encoding="utf-8"),
                                     skill_text(entry["expected_frontmatter_name"]))
        first_party = self.by_action("normalize-1p-symlinks")
        self.assertIn(("ai-native-engine", "asset-foundry"),
                      {(entry["repo_key"], entry["skill_name"]) for entry in first_party})
        for entry in first_party:
            key, name = entry["repo_key"], entry["skill_name"]
            with self.subTest("first-party", repository=key, skill=name):
                canonical = self.placement(key, "agents", name)
                self.assertTrue(canonical.is_dir() and not canonical.is_symlink(), canonical)
                self.assertEqual((canonical / "SKILL.md").read_text(encoding="utf-8"),
                                 skill_text(name))
                for harness in ("claude", "cursor"):
                    link = self.placement(key, harness, name)
                    self.assertTrue(link.is_symlink(), link)
                    self.assertEqual(os.readlink(link), relative_link(name))

    def assert_installed(self):
        """After the installer: exact contents and links in all fourteen checkouts."""
        stripe_skills = catalog_skills("vendor-stripe")
        self.assertTrue(stripe_skills)
        for key, slug in self.slugs.items():
            with self.subTest("installed", repository=key):
                packages = packages_targeting(slug) if slug else []
                installed = [skill for package in packages for skill in catalog_skills(package)]
                # Two packages placing one name, or a package and a local skill, would collide.
                self.assertEqual(len(installed), len(set(installed)), installed)
                for harness in HARNESS_DIRECTORIES:
                    local = self.local[key][harness]
                    self.assertFalse(local & set(installed), (harness, local & set(installed)))
                    self.assertEqual(self.names(key, harness), sorted(local | set(installed)))
                for package in packages:
                    for skill in catalog_skills(package):
                        canonical = self.placement(key, "agents", skill)
                        self.assertTrue(canonical.is_dir() and not canonical.is_symlink(),
                                        canonical)
                        source = ROOT / "plugins" / package / "skills" / skill / "SKILL.md"
                        self.assertEqual((canonical / "SKILL.md").read_bytes(),
                                         source.read_bytes())
                        for harness in ("claude", "cursor"):
                            link = self.placement(key, harness, skill)
                            self.assertTrue(link.is_symlink(), link)
                            self.assertEqual(os.readlink(link), relative_link(skill))
                settings = self.workspace / key / ".claude/settings.json"
                enabled = (json.loads(settings.read_text(encoding="utf-8"))["enabledPlugins"]
                           if settings.is_file() else {})
                self.assertEqual(set(enabled),
                                 {f"{package}@{MARKETPLACE}" for package in packages})
                has_stripe = key == "campps-payments"
                self.assertEqual("vendor-stripe" in packages, has_stripe)
                for skill in stripe_skills:
                    self.assertEqual(self.placement(key, "agents", skill).exists(), has_stripe)
        # The fixtures reach the catalog: these checkouts each took at least one package.
        for key in ("campps-payments", "campps-web-app", "home-lab", "sovereign-circuit"):
            self.assertTrue(packages_targeting(self.slugs[key]), key)

    def assert_eight_clients_plan_cleanly(self):
        tiers = json.loads(HARNESSES.read_text(encoding="utf-8"))["tiers"]
        declared = [client for tier in tiers.values() for client in tier["clients"]]
        self.assertCountEqual(declared, CLIENTS)
        repo_scoped = set(repo_scoped_packages())
        self.assertLessEqual(set(WAVE_3_PACKAGES), repo_scoped)
        home = self.scratch / "home"
        home.mkdir()
        empty_bin = self.scratch / "bin"
        empty_bin.mkdir()
        # No client binary is on this PATH, and a dry run never needs one.
        env = {"HOME": str(home), "PATH": str(empty_bin)}
        for client in CLIENTS:
            with self.subTest(client=client):
                result = run(INSTALLER, "--catalog", ROOT, "--client", client, "--dry-run",
                             env=env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                lines = result.stdout.splitlines()
                marked = {line.split()[1] for line in lines
                          if line.endswith(" not-applicable (repo-scoped)")}
                # Exactly the repo-scoped packages stay out of a global install.
                self.assertEqual(marked, repo_scoped)
                for package in WAVE_3_PACKAGES:
                    self.assertIn(f"{client} {package} not-applicable (repo-scoped)", lines)
                # The global packages still place or register something on this client.
                prefix = f"{client}: {PLACING_ACTION[client]}: "
                self.assertTrue([line for line in lines if line.startswith(prefix)],
                                f"no {prefix!r} line in the plan:\n{result.stdout}")
                self.assertEqual(list(home.iterdir()), [])

    def assert_gemini_desktop_bundle(self):
        out = self.scratch / "gemini-desktop"
        for arguments in ((), ("--check",)):
            result = run(GEMINI_COMPILER, "--root", ROOT, "--out", out, *arguments,
                         env=self.environment())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["max_enabled_chars"], GEMINI_MAX_ENABLED_CHARS)
        self.assertLessEqual(manifest["total_enabled_chars"], GEMINI_MAX_ENABLED_CHARS)
        enabled = [skill for skill in manifest["skills"] if skill["enabled"]]
        listing = "\n".join(f"- {skill['name']}: {skill['description']}" for skill in enabled)
        self.assertEqual(len(listing), manifest["total_enabled_chars"])
        documents = sorted(out.glob("*/SKILL.md"))
        self.assertCountEqual(
            [document.parent.name for document in documents],
            [skill["name"] for skill in manifest["skills"] if skill["custody"] == "catalog"],
        )
        self.assertTrue(documents)
        for document in documents:
            with self.subTest(compiled=document.parent.name):
                text = document.read_text(encoding="utf-8")
                self.assertLessEqual(len(text.splitlines()), GEMINI_MAX_SKILL_LINES)
                self.assertNotIn("${CLAUDE_PLUGIN_ROOT}", text)
                self.assertNotRegex(text, "[–—]")


class CatalogBudgetTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = clean_environment(home)

    def test_global_tier1_unchanged_and_informative_per_repo_listing_report(self):
        # Measure what the repository gate measures: run its validator and read the
        # listing it handed to its own size function.
        with mock.patch.object(check_repo, "implicit_listing_size",
                               wraps=check_repo.implicit_listing_size) as measure:
            self.assertEqual(check_repo.check_skill_frontmatter(ROOT), [])
        measure.assert_called_once()
        tier1 = list(measure.call_args.args[0])
        self.assertTrue(tier1)
        global_size = check_repo.implicit_listing_size(tier1)
        self.assertEqual(global_size, GLOBAL_LISTING_CHARS)
        self.assertLess(global_size, check_repo.MAX_GLOBAL_LISTING_CHARS)
        # No repo-scoped skill reaches the global listing.
        global_names = {name for name, _ in tier1}
        for package in WAVE_3_PACKAGES:
            self.assertEqual(port_config.package_installation_scope(ROOT, package), "repo")
            self.assertFalse(global_names & set(catalog_skills(package)), package)

        self.assertEqual(port_config.package_target_repos(ROOT, "vendor-stripe"),
                         ("infiquetra/campps-payments",))
        descriptor = json.loads((ROOT / "ports/vendor-stripe.json").read_text(encoding="utf-8"))
        self.assertEqual(descriptor["installation"]["target_repos"],
                         ["infiquetra/campps-payments"])

        result = run(LICENSE_ISOLATION, env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        counts = re.search(r"\((\d+) derived vendor package\(s\), (\d+) pin\(s\), "
                           r"(\d+) scanner waiver\(s\)\)", result.stdout)
        self.assertIsNotNone(counts, result.stdout)
        derived, pins, _waivers = map(int, counts.groups())
        self.assertEqual(derived, pins)
        self.assertGreaterEqual(derived, 15)

        report = self.per_repository_report(tier1)
        slugs = {slug for package in repo_scoped_packages()
                 for slug in port_config.package_target_repos(ROOT, package)}
        self.assertEqual(set(report), slugs)
        self.assertIn("infiquetra/campps-payments", report)
        for slug, row in report.items():
            with self.subTest(repository=slug):
                self.assertTrue(row["packages"])
                self.assertGreaterEqual(row["combined_chars"], global_size)
                self.assertEqual("vendor-stripe" in row["packages"],
                                 slug == "infiquetra/campps-payments")
        # Informative only. The 2026-12-05 operator ruling dropped the per-repository
        # count gate, so no row here can fail the build for being large.
        widest = max(report, key=lambda slug: report[slug]["combined_chars"])
        most = max(report, key=lambda slug: report[slug]["implicit_skills"])
        lines = [
            "",
            f"Agent Plugins 3.3 listing report: global implicit listing {global_size} "
            f"characters; {len(report)} target repositories",
            f"  largest combined listing: {widest} at "
            f"{report[widest]['combined_chars']} characters",
            f"  most implicit skills: {most} with {report[most]['implicit_skills']}",
            f"  {'repository':<46} {'packages':>8} {'implicit':>8} {'explicit':>8} "
            f"{'repo chars':>10} {'combined':>8}",
        ]
        for slug in sorted(report):
            row = report[slug]
            lines.append(
                f"  {slug:<46} {len(row['packages']):>8} {row['implicit_skills']:>8} "
                f"{row['explicit_only_skills']:>8} {row['repo_chars']:>10} "
                f"{row['combined_chars']:>8}"
            )
        print("\n".join(lines), file=sys.stderr)

    def per_repository_report(self, tier1):
        """For each target repository: its packages, skill counts, and listing sizes."""
        report = {}
        for package in repo_scoped_packages():
            explicit = set(port_config.package_explicit_only_skills(ROOT, package))
            skills = ROOT / "plugins" / package / "skills"
            pairs = [(skill, description(skills / skill / "SKILL.md"))
                     for skill in catalog_skills(package) if skill not in explicit]
            for slug in port_config.package_target_repos(ROOT, package):
                row = report.setdefault(slug, {"packages": [], "implicit": [],
                                               "explicit_only_skills": 0})
                row["packages"].append(package)
                row["implicit"].extend(pairs)
                row["explicit_only_skills"] += len(explicit)
        for row in report.values():
            implicit = row.pop("implicit")
            row["implicit_skills"] = len(implicit)
            row["repo_chars"] = check_repo.implicit_listing_size(implicit)
            row["combined_chars"] = check_repo.implicit_listing_size(tier1 + implicit)
        return report


if __name__ == "__main__":
    unittest.main()
