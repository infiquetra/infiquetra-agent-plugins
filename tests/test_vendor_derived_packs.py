"""The commit-pinned ``vendor-*`` packages derived from third-party skill repositories.

Everything here is offline and standard library only. No upstream checkout is
read: each test compares the committed package trees with the port descriptors,
the provenance manifests and the repository's own gates.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PLUGINS = ROOT / "plugins"
PORTS = ROOT / "ports"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_repo  # noqa: E402
import port_config  # noqa: E402

BYTE_COPY = check_repo.BYTE_COPY
TRANSFORM = check_repo.TRANSFORM
TARGET_OWNED = check_repo.TARGET_OWNED
FRONTMATTER_RULE = "normalize-agent-skill-frontmatter"
VENDOR_SKILL_RULE = "normalize-vendor-skill"
COMMIT = re.compile(r"[0-9a-f]{40}")
STRICT_SEMVER = re.compile(r"\d+\.\d+\.\d+")
ORGANIZATION = "infiquetra/"

# The twelve packages this unit ships, each with the one upstream repository it
# is derived from and that upstream's license.
EXPECTED_PACKAGES = {
    "vendor-aws-iam": ("aws/agent-toolkit-for-aws", "Apache-2.0"),
    "vendor-bevy": ("chrisgliddon/bevy-skills", "MIT"),
    "vendor-blender-kiln": ("elithril/blender-kiln", "MIT"),
    "vendor-deepmind-mujoco": ("google-deepmind/mujoco", "Apache-2.0"),
    "vendor-gamedev-skills": ("gamedev-skills/awesome-gamedev-agent-skills", "Apache-2.0"),
    "vendor-grafana": ("grafana/skills", "Apache-2.0"),
    "vendor-hf-ml": ("huggingface/skills", "Apache-2.0"),
    "vendor-impeccable": ("pbakaus/impeccable", "Apache-2.0"),
    "vendor-playwright-cli": ("microsoft/playwright-cli", "Apache-2.0"),
    "vendor-stripe": ("stripe/ai", "MIT"),
    "vendor-trailofbits": ("trailofbits/skills", "CC-BY-SA-4.0"),
    "vendor-vercel-react": ("vercel-labs/agent-skills", "MIT"),
}

EXPECTED_SKILLS = {
    "vendor-aws-iam": {"aws-iam"},
    "vendor-bevy": {
        "bevy-assets",
        "bevy-core-concepts",
        "bevy-diagnostics-profiling",
        "bevy-ecs-components",
        "bevy-ecs-queries",
        "bevy-ecs-systems",
    },
    "vendor-blender-kiln": {"blender-kiln"},
    "vendor-deepmind-mujoco": {"mujoco-python", "mujoco-spec-editing"},
    "vendor-gamedev-skills": {
        "ai-behavior-trees-utility-ai",
        "audio-design",
        "camera-systems",
        "create-game-assets",
        "dialogue-systems",
        "game-ai",
        "game-docs",
        "game-feel",
        "game-ui-ux",
        "performance-optimization",
        "procedural-gen",
        "prototype-fast",
        "save-systems",
        "shader-programming",
        "survival-crafting",
        "unity-build-pipeline",
        "unity-build-size",
        "unity-csharp-scripting",
        "unity-input-system",
    },
    "vendor-grafana": {
        "alerting-irm",
        "dashboarding",
        "grafana-oss",
        "mimir",
        "prometheus",
        "promql",
        "tempo",
    },
    "vendor-hf-ml": {"hf-cli", "huggingface-datasets", "trl-training"},
    "vendor-impeccable": {"impeccable"},
    "vendor-playwright-cli": {"playwright-cli"},
    "vendor-stripe": {"stripe-best-practices"},
    "vendor-trailofbits": {
        "agentic-actions-auditor",
        "dwarf-expert",
        "fp-check",
        "property-based-testing",
        "rust-review",
        "sharp-edges",
    },
    "vendor-vercel-react": {
        "composition-patterns",
        "react-best-practices",
        "web-design-guidelines",
    },
}

# Skills the model may load on its own inside a target repository. Every other
# skill in these packages runs only when named.
EXPECTED_IMPLICIT_SKILLS = {
    "vendor-bevy": {"bevy-core-concepts"},
    "vendor-deepmind-mujoco": {"mujoco-python", "mujoco-spec-editing"},
    "vendor-gamedev-skills": {"game-docs", "game-feel", "game-ui-ux"},
    "vendor-stripe": {"stripe-best-practices"},
}

AWS_IAM_TARGETS = tuple(
    ORGANIZATION + name
    for name in (
        "campps-platform",
        "campps-contracts",
        "campps-identity-access",
        "campps-tenant-setup",
        "campps-coppa-consent",
        "campps-registration",
        "campps-payments",
        "campps-health-forms",
        "campps-activities-achievements",
        "campps-staff-management",
        "campps-web-app",
        "campps-marketing",
        "campps-e2e-canary",
        "campps-support",
        "caliber-contracts",
        "caliber-core",
        "caliber-content",
        "caliber-platform",
        "caliber-minor-vault",
        "caliber-connectors",
        "caliber-ai-gateway",
        "caliber-data-graph",
        "caliber-infra",
        "infiquetra-aws-infra",
    )
)

PLAYWRIGHT_TARGETS = tuple(
    ORGANIZATION + name
    for name in (
        "campps-web-app",
        "campps-marketing",
        "caliber-marketing-site",
        "caliber-web",
        "caliber-ops-console",
        "caliber-e2e",
        "infiquetra-website",
        "galdris",
    )
)

TRAILOFBITS_TARGETS = tuple(
    ORGANIZATION + name
    for name in (
        "caliber-minor-vault",
        "campps-coppa-consent",
        "campps-payments",
        "sovereign-circuit",
        "caliber-core",
        "home-lab",
        ".github",
    )
)

PLAYWRIGHT_COMMIT = "bca79d3697a752a0b7fbfaeb09bcff18b9dab0a2"
HF_ML_COMMIT = "b76dfd959d2b2efdd4ccd385df702a962b659cf2"
PLAYWRIGHT_PACKAGE = "@playwright/cli"
PLAYWRIGHT_LOCAL_PROBE = "npx --no-install playwright --version"


def _load_checker():
    path = SCRIPTS / "ci" / "check_vendor_license_isolation.py"
    spec = importlib.util.spec_from_file_location("check_vendor_license_isolation", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _descriptor(package: str) -> dict:
    return json.loads((PORTS / f"{package}.json").read_text(encoding="utf-8"))


def _provenance(package: str) -> dict:
    return json.loads((PLUGINS / package / "PROVENANCE.json").read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _derived_vendor_packages() -> list[str]:
    """Every ``vendor-*`` descriptor that declares an upstream source."""
    names = []
    for path in sorted(PORTS.glob("vendor-*.json")):
        if "source" in json.loads(path.read_text(encoding="utf-8")):
            names.append(path.stem)
    return names


def _package_files(package: str) -> set[str]:
    root = PLUGINS / package
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def _skill_frontmatter(package: str, skill: str) -> dict[str, str]:
    document = PLUGINS / package / "skills" / skill / "SKILL.md"
    fields = check_repo.read_frontmatter(document.read_text(encoding="utf-8"))
    assert fields is not None, f"{document} has no frontmatter"
    return fields


def _tier1_listing(skip_vendor: bool) -> list[tuple[str, str]]:
    """The global implicit skill listing, built the way ``check_repo`` builds it."""
    listing: list[tuple[str, str]] = []
    for plugin_dir in check_repo.plugin_directories(ROOT):
        if skip_vendor and plugin_dir.name in EXPECTED_PACKAGES:
            continue
        skills = plugin_dir / "skills"
        if not skills.is_dir():
            continue
        scope = port_config.package_installation_scope(ROOT, plugin_dir.name)
        explicit = port_config.package_explicit_only_skills(ROOT, plugin_dir.name)
        for skill_dir in sorted(path for path in skills.iterdir() if path.is_dir()):
            if scope == "repo" or skill_dir.name in explicit:
                continue
            fields = check_repo.read_frontmatter(
                (skill_dir / check_repo.SKILL_DOCUMENT_NAME).read_text(encoding="utf-8")
            )
            listing.append((skill_dir.name, (fields or {}).get("description", "")))
    return listing


class VendorDerivedPackTests(unittest.TestCase):
    maxDiff = None

    def test_all_vendor_packages_verify_provenance_digests_offline(self) -> None:
        derived = _derived_vendor_packages()
        self.assertLessEqual(set(EXPECTED_PACKAGES), set(derived))

        for package in derived:
            with self.subTest(package=package):
                descriptor = _descriptor(package)
                manifest = _provenance(package)
                root = PLUGINS / package

                self.assertEqual(descriptor["schema_version"], "5")
                self.assertEqual(descriptor["installation"]["scope"], "repo")
                self.assertEqual(descriptor["installation"]["tiers"], ["full"])
                self.assertEqual(descriptor["source"]["layout"], "agent-skills")
                self.assertEqual(manifest["source_repository"], descriptor["source"]["repository"])
                self.assertRegex(manifest["source_commit"], COMMIT)
                self.assertEqual(manifest["generated_by"], "scripts/sync_vendor_source.py")

                recorded: set[str] = set()
                for entry in manifest["files"]:
                    path = entry["path"]
                    recorded.add(path)
                    target = root / path
                    self.assertTrue(target.is_file(), f"{package}: {path} is recorded but absent")
                    kind = entry["classification"]
                    self.assertIn(kind, (BYTE_COPY, TRANSFORM, TARGET_OWNED))
                    if kind == TARGET_OWNED:
                        continue
                    self.assertEqual(
                        _sha256(target), entry["sha256"], f"{package}: {path} digest differs"
                    )
                    self.assertTrue(entry["source_path"], f"{package}: {path} names no source")
                    if kind == TRANSFORM:
                        self.assertRegex(entry["source_sha256"], r"^[0-9a-f]{64}$")
                        self.assertIn(entry["transform"], (FRONTMATTER_RULE, VENDOR_SKILL_RULE))
                # The manifest is closed: no file sits in the package unrecorded.
                self.assertEqual(recorded | {"PROVENANCE.json"}, _package_files(package))

        for package, (repository, license_name) in EXPECTED_PACKAGES.items():
            with self.subTest(package=package, check="identity"):
                descriptor = _descriptor(package)
                self.assertEqual(
                    descriptor["source"]["repository"], f"https://github.com/{repository}"
                )
                portable = json.loads((PLUGINS / package / "plugin.json").read_text("utf-8"))
                self.assertEqual(portable["license"], license_name)
                skills = {path.name for path in (PLUGINS / package / "skills").iterdir()}
                self.assertEqual(skills, EXPECTED_SKILLS[package])
                explicit = set(descriptor["installation"].get("explicit_only_skills", []))
                implicit = EXPECTED_IMPLICIT_SKILLS.get(package, set())
                self.assertEqual(explicit, EXPECTED_SKILLS[package] - implicit)
                for skill in sorted(skills):
                    switch = _skill_frontmatter(package, skill).get("disable-model-invocation")
                    self.assertEqual(switch == "true", skill in explicit, f"{package}/{skill}")
                for name in ("README.md", "CHANGELOG.md", ".claude-plugin/plugin.json",
                             ".codex-plugin/plugin.json"):
                    self.assertTrue((PLUGINS / package / name).is_file(), f"{package}: {name}")

        self.assertEqual(_provenance("vendor-playwright-cli")["source_commit"], PLAYWRIGHT_COMMIT)
        self.assertEqual(_provenance("vendor-hf-ml")["source_commit"], HF_ML_COMMIT)

        # The repository gate reads the same manifests and must agree.
        gate = [
            error
            for error in check_repo.check_provenance_manifests(ROOT)
            if any(f"plugins/{package}/" in error for package in derived)
        ]
        self.assertEqual(gate, [])

    def test_vendor_stripe_targets_exclusively_campps_payments(self) -> None:
        descriptor = _descriptor("vendor-stripe")
        self.assertEqual(
            descriptor["installation"]["target_repos"], [ORGANIZATION + "campps-payments"]
        )
        self.assertEqual(descriptor["installation"]["scope"], "repo")
        self.assertEqual(port_config.package_installation_scope(ROOT, "vendor-stripe"), "repo")
        prefixes = descriptor["source"]["included_prefixes"]
        self.assertEqual(
            prefixes["providers/agent-plugins/plugin/skills/stripe-best-practices"],
            "skills/stripe-best-practices",
        )
        self.assertEqual(_skill_frontmatter("vendor-stripe", "stripe-best-practices")["name"],
                         "stripe-best-practices")
        self.assertTrue((PLUGINS / "vendor-stripe" / "LICENSE").is_file())
        # No other derived vendor package reaches the payments repository by
        # accident through the Stripe skill.
        for package in _derived_vendor_packages():
            if package == "vendor-stripe":
                continue
            self.assertFalse(
                (PLUGINS / package / "skills" / "stripe-best-practices").exists(), package
            )

    def test_vendor_trailofbits_isolates_cc_by_sa_byte_copies_references_and_sets_explicit_only(
        self,
    ) -> None:
        package = "vendor-trailofbits"
        descriptor = _descriptor(package)
        manifest = _provenance(package)
        skills = EXPECTED_SKILLS[package]

        self.assertEqual(descriptor["installation"]["target_repos"], list(TRAILOFBITS_TARGETS))
        self.assertEqual(set(descriptor["installation"]["explicit_only_skills"]), skills)
        portable = json.loads((PLUGINS / package / "plugin.json").read_text("utf-8"))
        self.assertEqual(portable["license"], "CC-BY-SA-4.0")

        # Share-alike material stays in this package: the gate finds no marker
        # elsewhere, and no other derived package claims the license.
        checker = _load_checker()
        self.assertEqual(checker.check_license_isolation(ROOT), [])

        # The marker is not the only guard. A copy of any upstream-derived file
        # is refused by its bytes, so share-alike text cannot leave the package
        # under another name with its license line removed. Every derived file
        # of 128 bytes or more is tried, in a copy of the package tree.
        derived = {
            entry["path"] for entry in manifest["files"]
            if entry["classification"] in (BYTE_COPY, TRANSFORM) and entry["path"] != "LICENSE"
        }
        long_enough = {
            path for path in derived if (PLUGINS / package / path).stat().st_size >= 128
        }
        self.assertGreaterEqual(len(long_enough), 40)
        digests = checker.share_alike_digests(ROOT)
        self.assertEqual(
            set(digests),
            {hashlib.sha256((PLUGINS / package / path).read_bytes()).hexdigest()
             for path in long_enough},
        )
        reference = "skills/sharp-edges/references/lang-rust.md"
        self.assertIn(reference, long_enough)
        self.assertNotIn(b"cc-by-sa", (PLUGINS / package / reference).read_bytes().lower())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(PLUGINS / package, root / "plugins" / package)
            self.assertEqual(checker.check_license_isolation(root), [])
            copies = {}
            for number, path in enumerate(sorted(long_enough)):
                other = "reviews" if number % 2 else "vendor-stripe"
                copy = root / "plugins" / other / "skills" / "borrowed" / f"note-{number}.txt"
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(PLUGINS / package / path, copy)
                copies[copy.relative_to(root).as_posix()] = path
            errors = checker.check_license_isolation(root)
            self.assertEqual(len(errors), len(copies), errors[:3])
            for copied in copies:
                self.assertTrue(
                    any(error.startswith(f"{copied}: holds the same bytes as the CC-BY-SA file "
                                         f"plugins/{package}/")
                        and error.endswith(f"outside plugins/{package}/") for error in errors),
                    copied,
                )
            number = sorted(long_enough).index(reference)
            other = "reviews" if number % 2 else "vendor-stripe"
            self.assertIn(
                f"plugins/{other}/skills/borrowed/note-{number}.txt: holds the same bytes as "
                f"the CC-BY-SA file plugins/{package}/{reference}, outside plugins/{package}/",
                errors,
            )
        for other in _derived_vendor_packages():
            if other == package:
                continue
            other_license = json.loads((PLUGINS / other / "plugin.json").read_text("utf-8"))[
                "license"
            ]
            self.assertNotIn("CC-BY-SA", other_license.upper(), other)

        license_text = (PLUGINS / package / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("Attribution-ShareAlike 4.0 International", license_text)

        skill_documents = {f"skills/{skill}/SKILL.md" for skill in skills}
        transformed = {}
        for entry in manifest["files"]:
            if entry["classification"] == TRANSFORM:
                transformed[entry["path"]] = entry["transform"]
            elif entry["classification"] == BYTE_COPY:
                # References, images and the license are upstream bytes.
                self.assertNotIn(entry["path"], skill_documents)
        # Only the six skill documents are transformed, and only by a rule
        # that rewrites frontmatter (and, for the one document over the line
        # budget, cuts it at a heading).
        self.assertEqual(set(transformed), skill_documents)
        for path, rule in transformed.items():
            expected = VENDOR_SKILL_RULE if path == "skills/rust-review/SKILL.md" else FRONTMATTER_RULE
            self.assertEqual(rule, expected, path)

        byte_copied = {
            entry["path"] for entry in manifest["files"] if entry["classification"] == BYTE_COPY
        }
        self.assertIn("LICENSE", byte_copied)
        references = {path for path in byte_copied if "/references/" in path}
        self.assertTrue(references)
        on_disk_references = {
            path for path in _package_files(package) if "/references/" in path
        }
        self.assertEqual(references, on_disk_references)

        for skill in sorted(skills):
            fields = _skill_frontmatter(package, skill)
            self.assertEqual(fields["disable-model-invocation"], "true", skill)
            self.assertEqual(fields["name"], skill)

    def test_vendor_trailofbits_rust_review_stays_trimmed_and_its_limits_are_documented(
        self,
    ) -> None:
        package = "vendor-trailofbits"
        document = (PLUGINS / package / "skills" / "rust-review" / "SKILL.md").read_text("utf-8")
        lines = document.splitlines()
        # Upstream is 406 lines. The catalog limit is 400 and is not relaxed for
        # this file: the copy is cut at a heading and names where the rest is.
        self.assertLessEqual(len(lines), check_repo.MAX_SKILL_LINES)
        self.assertEqual(check_repo.MAX_SKILL_LINES, 400)
        self.assertIn("Trimmed deterministically to stay within the 400-line skill budget",
                      lines[-1])
        self.assertIn("plugins/rust-review/skills/rust-review/SKILL.md", lines[-1])
        entries = {entry["path"]: entry for entry in _provenance(package)["files"]}
        self.assertEqual(entries["skills/rust-review/SKILL.md"]["transform"], VENDOR_SKILL_RULE)

        # The skill names subagents and a plugin directory that belong to an
        # upstream plugin called rust-review. This package has another name, so
        # the upstream agents, prompts and scripts are not carried, and the
        # README says what that costs.
        for name in ("rust-review:rust-review-worker", "rust-review:rust-review-dedup-judge",
                     "rust-review:rust-review-fp-judge"):
            self.assertIn(name, document)
        portable = json.loads((PLUGINS / package / "plugin.json").read_text("utf-8"))
        self.assertNotEqual(portable["name"], "rust-review")
        carried = {path for path in _package_files(package) if path.startswith("skills/rust-review/")}
        self.assertEqual(
            carried, {"skills/rust-review/SKILL.md", "skills/rust-review/agents/openai.yaml"}
        )
        for directory in ("agents", "prompts", "scripts"):
            self.assertFalse((PLUGINS / package / directory).exists(), directory)
        readme = (PLUGINS / package / "README.md").read_text(encoding="utf-8")
        for statement in (
            "406 lines",
            "400-line limit",
            "plugins/rust-review/skills/rust-review/SKILL.md",
            "rust-review does not run a full review from this package",
            "rust-review:rust-review-worker",
            "plugins/rust-review/prompts/clusters/unsafe-boundary.md",
        ):
            self.assertIn(statement, readme)

    def test_vendor_blender_kiln_carries_the_render_helper_its_skill_runs(self) -> None:
        package = "vendor-blender-kiln"
        helper = "skills/blender-kiln/tools/review_renders.py"
        entries = {entry["path"]: entry for entry in _provenance(package)["files"]}
        self.assertEqual(entries[helper]["classification"], BYTE_COPY)
        self.assertEqual(entries[helper]["source_path"], "plugin/tools/review_renders.py")
        payload = (PLUGINS / package / helper).read_bytes()
        self.assertEqual(hashlib.sha256(payload).hexdigest(), entries[helper]["sha256"])
        # The helper is Python that parses, and it is the only tool carried.
        compile(payload, helper, "exec")
        self.assertEqual(
            {path for path in _package_files(package) if path.startswith("skills/")},
            {"skills/blender-kiln/SKILL.md", "skills/blender-kiln/agents/openai.yaml", helper},
        )
        skill = (PLUGINS / package / "skills" / "blender-kiln" / "SKILL.md").read_text("utf-8")
        self.assertIn("`tools/review_renders.py MODEL... --out DIR`", skill)
        descriptor = _descriptor(package)
        self.assertEqual(
            descriptor["source"]["included_prefixes"]["plugin/tools/review_renders.py"], helper
        )
        self.assertIn("plugin/tools/review_renders.py", descriptor["custody"]["byte_copies"])
        readme = (PLUGINS / package / "README.md").read_text(encoding="utf-8")
        self.assertIn("tools/review_renders.py", readme)
        self.assertIn("open_blender.py", readme)

    def test_vendor_aws_iam_targets_24_repos_and_drops_aws_serverless(self) -> None:
        package = "vendor-aws-iam"
        descriptor = _descriptor(package)
        manifest = _provenance(package)

        targets = descriptor["installation"]["target_repos"]
        self.assertEqual(len(targets), 24)
        self.assertEqual(targets, list(AWS_IAM_TARGETS))
        self.assertEqual(len([name for name in targets if "/campps-" in name]), 14)
        self.assertEqual(len([name for name in targets if "/caliber-" in name]), 9)
        self.assertEqual(descriptor["installation"]["explicit_only_skills"], ["aws-iam"])

        dropped = descriptor["custody"]["dropped_from_source"]
        self.assertTrue(dropped)
        for path in dropped:
            self.assertTrue(path.startswith("skills/core-skills/aws-serverless/"), path)
        self.assertIn("skills/core-skills/aws-serverless/SKILL.md", dropped)
        self.assertIn("aws-serverless-polyglot", descriptor["provenance"]["dropped_reason"])
        self.assertEqual(
            sorted(entry["source_path"] for entry in manifest["removed_from_source"]),
            sorted(dropped),
        )

        skills = {path.name for path in (PLUGINS / package / "skills").iterdir()}
        self.assertEqual(skills, {"aws-iam"})
        carried = " ".join(entry["path"] for entry in manifest["files"])
        self.assertNotIn("aws-serverless", carried)
        # The authored package stays the only Lambda and CDK authority.
        self.assertTrue((PLUGINS / "aws-serverless-polyglot" / "plugin.json").is_file())

    def test_vendor_playwright_cli_pins_npm_global_version_and_preserves_local_probe(self) -> None:
        package = "vendor-playwright-cli"
        descriptor = _descriptor(package)
        manifest = _provenance(package)

        self.assertEqual(descriptor["installation"]["target_repos"], list(PLAYWRIGHT_TARGETS))
        self.assertEqual(manifest["source_commit"], PLAYWRIGHT_COMMIT)
        pins = descriptor["source"]["semver_pins"]
        self.assertEqual(list(pins), [PLAYWRIGHT_PACKAGE])
        version = pins[PLAYWRIGHT_PACKAGE]
        self.assertRegex(version, f"^{STRICT_SEMVER.pattern}$")

        rules = {
            entry["path"]: entry["rule"] for entry in descriptor["custody"]["entrypoint_transforms"]
        }
        self.assertEqual(rules, {"skills/playwright-cli/SKILL.md": VENDOR_SKILL_RULE})

        skill = (PLUGINS / package / "skills" / "playwright-cli" / "SKILL.md").read_text("utf-8")
        self.assertIn(f"npm install -g {PLAYWRIGHT_PACKAGE}@{version}", skill)
        self.assertLessEqual(len(skill.splitlines()), 395)
        self.assertEqual(_skill_frontmatter(package, "playwright-cli")["disable-model-invocation"],
                         "true")

        # The package is never installed from a moving tag, anywhere it is named.
        texts = {
            path: (PLUGINS / package / path).read_text(encoding="utf-8")
            for path in _package_files(package)
            if path.endswith(".md")
        }
        for path, text in texts.items():
            self.assertNotIn(f"{PLAYWRIGHT_PACKAGE}@latest", text, path)
        # The local probe carries no version to pin and is left as upstream wrote it.
        self.assertTrue(
            any(PLAYWRIGHT_LOCAL_PROBE in text for text in texts.values()),
            "the local playwright probe is no longer carried",
        )
        self.assertIn("Bash(npx --no-install playwright:*)", skill)

    def test_zero_js_ts_sources_and_zero_global_implicit_listing_growth(self) -> None:
        for package in _derived_vendor_packages():
            with self.subTest(package=package):
                modules = sorted(
                    path
                    for path in _package_files(package)
                    if path.lower().endswith(check_repo.ENGINE_MODULE_SUFFIXES)
                )
                self.assertEqual(modules, [])
                self.assertEqual(port_config.package_installation_scope(ROOT, package), "repo")

        with_vendor = check_repo.implicit_listing_size(_tier1_listing(skip_vendor=False))
        without_vendor = check_repo.implicit_listing_size(_tier1_listing(skip_vendor=True))
        self.assertEqual(with_vendor, without_vendor)
        self.assertLess(with_vendor, check_repo.MAX_GLOBAL_LISTING_CHARS)

        # Upstream JavaScript that sat under a carried prefix is recorded as dropped.
        dropped = _descriptor("vendor-impeccable")["custody"]["dropped_from_source"]
        self.assertTrue(dropped)
        for path in dropped:
            self.assertTrue(path.lower().endswith(check_repo.ENGINE_MODULE_SUFFIXES), path)


if __name__ == "__main__":
    unittest.main()
