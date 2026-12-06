"""Test the mobile and wearable packs offline: custody, placement, and the two scripts.

Nothing here opens a network connection, starts a compiler, or reads an Xcode
installation. The derived packages are checked against the provenance manifests
committed beside them, the installer runs against scratch checkouts, and the
two scripts run against fixtures written into a temporary directory.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import check_repo  # noqa: E402
import check_vendor_license_isolation as isolation  # noqa: E402
import port_config  # noqa: E402

INSTALLER = ROOT / "scripts/install_client.py"
XCODE_SYNC = ROOT / "scripts/sync_xcode_agent_docs.py"
GARMIN = "mobile-garmin-connectiq"
CHECKER = ROOT / "plugins" / GARMIN / "skills/connectiq-monkeyc/scripts/check_connectiq_build.py"
MARKET = "infiquetra-agent-plugins"
GLOBAL_LISTING_CHARS = 1800
TRIMMED_SKILL_MAX_LINES = 395

ANDROID_REPOS = ("infiquetra/caliber-android", "infiquetra/campps-android")
APPLE_REPOS = (
    "infiquetra/caliber-apple",
    "infiquetra/campps-ios",
    "infiquetra/galdris",
    "infiquetra/argus",
    "infiquetra/caliber-core",
    "infiquetra/caliber-contracts",
    "infiquetra/caliber-design-system",
)

#: The three derived packs: upstream slug, license, license file, target
#: repositories, and each skill with whether it is explicit-only.
DERIVED = {
    "vendor-android": {
        "repository": "android/skills",
        "license": "Apache-2.0",
        "license_file": "LICENSE.txt",
        "targets": ANDROID_REPOS,
        "skills": {"agp-9-upgrade": True, "wear-compose-m3": False},
    },
    "vendor-apple-swift": {
        "repository": "AvdLee/SwiftUI-Agent-Skill",
        "license": "MIT",
        "license_file": "LICENSE",
        "targets": APPLE_REPOS,
        "skills": {"swiftui-expert-skill": False},
    },
    "vendor-apple-app-intents": {
        "repository": "n0an/App-Intents-Agent-Skill",
        "license": "MIT",
        "license_file": "LICENSE",
        "targets": APPLE_REPOS,
        "skills": {"app-intents": True},
    },
}
TARGET_OWNED = (
    ".claude-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    "CHANGELOG.md",
    "README.md",
    "plugin.json",
)
EXPLICIT_ONLY_POLICY = "policy:\n  allow_implicit_invocation: false\n"

spec = importlib.util.spec_from_file_location("check_connectiq_build", CHECKER)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

MANIFEST = """<?xml version="1.0" encoding="UTF-8"?>
<iq:manifest version="3" xmlns:iq="http://www.garmin.com/xml/connectiq">
  <iq:application id="0f8fad5b-d9cb-469f-a165-70867728950e" type="watchface"
      name="@Strings.AppName" entry="ExampleApp" {level}>
    <iq:products>
      {products}
    </iq:products>
    <iq:permissions>
      {permissions}
    </iq:permissions>
    <iq:languages><iq:language>eng</iq:language></iq:languages>
  </iq:application>
</iq:manifest>
"""


def manifest(
    level='minApiLevel="3.2.0"',
    products='<iq:product id="fenix7"/><iq:product id="venu3"/>',
    permissions='<iq:uses-permission id="Communications"/>',
):
    return MANIFEST.format(level=level, products=products, permissions=permissions)


def provenance(package):
    path = ROOT / "plugins" / package / check_repo.PROVENANCE_FILENAME
    return json.loads(path.read_text(encoding="utf-8"))


def entries(package):
    return {entry["path"]: entry for entry in provenance(package)["files"]}


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frontmatter(path):
    fields = check_repo.read_frontmatter(path.read_text(encoding="utf-8"))
    assert fields is not None, path
    return fields


class DerivedPackTests(unittest.TestCase):
    def test_vendor_android_and_apple_provenance_and_zero_global_router_chars(self):
        pins = json.loads((ROOT / "schemas/vendor-pins.json").read_text(encoding="utf-8"))
        for package, expected in DERIVED.items():
            with self.subTest(package=package):
                config = port_config.load(package, ROOT)
                self.assertFalse(config.is_authored)
                self.assertEqual(config.source.layout, port_config.AGENT_SKILLS_LAYOUT)
                self.assertEqual(port_config.package_installation_scope(ROOT, package), "repo")
                self.assertEqual(port_config.package_installation_tiers(ROOT, package), ("full",))
                self.assertCountEqual(
                    port_config.package_target_repos(ROOT, package), expected["targets"]
                )

                # The manifest, the descriptor and the pin name one upstream commit.
                manifest_document = provenance(package)
                commit = manifest_document["source_commit"]
                self.assertRegex(commit, r"\A[0-9a-f]{40}\Z")
                url = f"https://github.com/{expected['repository']}"
                self.assertEqual(manifest_document["source_repository"], url)
                self.assertEqual(config.source.repository, url)
                self.assertEqual(manifest_document["source_version"], config.source.pinned_version)
                self.assertEqual(
                    pins["packages"][package],
                    {
                        "package": package,
                        "repository": expected["repository"],
                        "branch": "main",
                        "commit": commit,
                        "license": expected["license"],
                    },
                )

                # Every upstream byte is recorded with the digest it has on disk.
                files = entries(package)
                directory = ROOT / "plugins" / package
                on_disk = {
                    path.relative_to(directory).as_posix()
                    for path in directory.rglob("*")
                    if path.is_file()
                    and path.name != check_repo.PROVENANCE_FILENAME
                    and "__pycache__" not in path.parts
                }
                self.assertEqual(set(files), on_disk)
                for relative, entry in files.items():
                    if entry["classification"] == check_repo.TARGET_OWNED:
                        self.assertNotIn("sha256", entry, relative)
                    else:
                        self.assertEqual(entry["sha256"], sha256(directory / relative), relative)
                for relative in TARGET_OWNED:
                    self.assertEqual(files[relative]["classification"], check_repo.TARGET_OWNED)
                self.assertEqual(
                    files[expected["license_file"]]["classification"], check_repo.BYTE_COPY
                )

                # The skills are the ones named, explicit-only exactly where stated.
                documents = sorted((directory / "skills").glob("*/SKILL.md"))
                self.assertCountEqual([doc.parent.name for doc in documents], expected["skills"])
                explicit = port_config.package_explicit_only_skills(ROOT, package)
                self.assertCountEqual(
                    explicit, [name for name, only in expected["skills"].items() if only]
                )
                for document in documents:
                    text = document.read_text(encoding="utf-8")
                    self.assertLessEqual(len(text.splitlines()), check_repo.MAX_SKILL_LINES)
                    switch = frontmatter(document).get("disable-model-invocation", "false")
                    self.assertEqual(switch == "true", document.parent.name in explicit)

                # No engine module source rides along with third-party prose.
                modules = [
                    name for name in on_disk if name.endswith(check_repo.ENGINE_MODULE_SUFFIXES)
                ]
                self.assertEqual(modules, [])

        self.assertEqual(
            [error for error in check_repo.check_provenance_manifests(ROOT) if "vendor-" in error],
            [],
        )
        errors, derived, pinned = isolation.check_pin_parity(ROOT, ROOT / isolation.DEFAULT_PINS)
        self.assertEqual(errors, [])
        self.assertGreaterEqual(derived, len(DERIVED))
        self.assertEqual(derived, pinned)
        self.assertEqual(isolation.check_license_isolation(ROOT), [])

        # Repo scope keeps every one of these skills out of the global listing.
        tier1 = []
        for plugin in check_repo.plugin_directories(ROOT):
            if port_config.package_installation_scope(ROOT, plugin.name) == "repo":
                continue
            explicit = port_config.package_explicit_only_skills(ROOT, plugin.name)
            for document in (plugin / "skills").glob("*/SKILL.md"):
                if document.parent.name not in explicit:
                    tier1.append((document.parent.name, frontmatter(document)["description"]))
        names = {name for name, _ in tier1}
        for package in (*DERIVED, GARMIN):
            for document in (ROOT / "plugins" / package / "skills").glob("*/SKILL.md"):
                self.assertNotIn(document.parent.name, names)
        self.assertEqual(check_repo.implicit_listing_size(tier1), GLOBAL_LISTING_CHARS)

    def test_no_ignore_rule_keeps_a_recorded_upstream_file_out_of_a_commit(self):
        # Upstream paths are not ours to choose: android/skills keeps reference
        # pages under a directory named build, which this repository ignores
        # everywhere else. A file git ignores is in the working tree, passes
        # every local check, and is missing from the commit.
        listed = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard",
             "-z", "--", "plugins"],
            capture_output=True, check=False,
        )  # fmt: skip
        if listed.returncode != 0:
            self.skipTest("not a git checkout")
        committable = {name for name in listed.stdout.decode("utf-8").split("\0") if name}
        manifests = sorted((ROOT / "plugins").glob(f"*/{check_repo.PROVENANCE_FILENAME}"))
        self.assertGreaterEqual(len(manifests), len(DERIVED))
        for manifest in manifests:
            package = manifest.parent.name
            recorded = {f"plugins/{package}/{path}" for path in entries(package)}
            self.assertEqual(sorted(recorded - committable), [], package)
        reference = "skills/agp-9-upgrade/references/android/build/releases"
        self.assertIn(f"{reference}/agp-9-0-0-release-notes.md", entries("vendor-android"))

    def test_vendor_apple_split_1_to_1_provenance_and_target_repos(self):
        swift = port_config.load("vendor-apple-swift", ROOT)
        intents = port_config.load("vendor-apple-app-intents", ROOT)
        # Two packages, two upstreams, one skill each, the same seven repositories.
        self.assertNotEqual(swift.source.repository, intents.source.repository)
        self.assertEqual(
            swift.source.included_prefixes,
            {"skills/swiftui-expert-skill": "skills/swiftui-expert-skill", "LICENSE": "LICENSE"},
        )
        self.assertEqual(
            intents.source.included_prefixes,
            {"app-intents": "skills/app-intents", "LICENSE": "LICENSE"},
        )
        for config in (swift, intents):
            self.assertCountEqual(config.target_repos, APPLE_REPOS)
            self.assertEqual(config.source.package_path, port_config.ROOT_PACKAGE_PATH)

        # The SwiftUI skill is carried byte for byte and stays implicit.
        files = entries("vendor-apple-swift")
        skill = "skills/swiftui-expert-skill"
        for relative, entry in files.items():
            if relative.startswith(f"{skill}/"):
                self.assertEqual(entry["classification"], check_repo.BYTE_COPY, relative)
                self.assertEqual(entry["source_path"], relative)
        self.assertEqual(swift.explicit_only_skills, ())
        # Codex metadata is this repository's to generate, so upstream's is not carried.
        self.assertNotIn(f"{skill}/agents/openai.yaml", files)
        dropped = {item["source_path"] for item in provenance("vendor-apple-swift")["removed_from_source"]}
        self.assertIn(f"{skill}/agents/openai.yaml", dropped)
        self.assertTrue(all(path.startswith(f"{skill}/a") for path in dropped), dropped)
        for entrypoint in swift.assessment.entrypoints:
            self.assertEqual(files[entrypoint]["classification"], check_repo.BYTE_COPY)

        # The App Intents skill is explicit-only, and its one changed file says how.
        files = entries("vendor-apple-app-intents")
        self.assertEqual(intents.explicit_only_skills, ("app-intents",))
        changed = {
            relative: entry
            for relative, entry in files.items()
            if entry["classification"] == check_repo.TRANSFORM
        }
        self.assertEqual(list(changed), ["skills/app-intents/SKILL.md"])
        record = changed["skills/app-intents/SKILL.md"]
        self.assertEqual(record["transform"], "normalize-vendor-skill")
        self.assertEqual(record["source_path"], "app-intents/SKILL.md")
        self.assertNotEqual(record["source_sha256"], record["sha256"])
        document = ROOT / "plugins/vendor-apple-app-intents/skills/app-intents/SKILL.md"
        text = document.read_text(encoding="utf-8")
        self.assertLessEqual(len(text.splitlines()), TRIMMED_SKILL_MAX_LINES)
        self.assertEqual(frontmatter(document)["disable-model-invocation"], "true")
        self.assertTrue(
            text.endswith(
                "> Trimmed deterministically to stay within the 400-line skill budget. Full "
                f"upstream source: {intents.source.repository} (app-intents/SKILL.md).\n"
            )
        )
        # The trim cut the closing index, so each reference must still be named above it.
        references = sorted((document.parent / "references").glob("*.md"))
        self.assertGreater(len(references), 0)
        for reference in references:
            self.assertIn(f"references/{reference.name}", text)
            relative = f"skills/app-intents/references/{reference.name}"
            self.assertEqual(files[relative]["classification"], check_repo.BYTE_COPY)
        policy = "skills/app-intents/agents/openai.yaml"
        self.assertEqual(files[policy]["classification"], check_repo.TARGET_OWNED)
        self.assertEqual((document.parents[2] / policy).read_text(), EXPLICIT_ONLY_POLICY)


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def checkout(self, name):
        child = self.workspace / name
        subprocess.run(["git", "init", "-q", str(child)], check=True)
        subprocess.run(
            ["git", "-C", str(child), "remote", "add", "origin",
             f"https://github.com/infiquetra/{name}.git"],
            check=True,
        )  # fmt: skip
        return child

    def install(self, *packages):
        selected = [argument for package in packages for argument in ("--package", package)]
        for mode in ("--execute", "--check"):
            result = subprocess.run(
                [sys.executable, str(INSTALLER), "--catalog", str(ROOT), "--workspace",
                 str(self.workspace), *selected, mode],
                capture_output=True, text=True, check=False,
            )  # fmt: skip
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def assert_placed(self, repo, packages):
        expected = {
            document.parent.name: document
            for package in packages
            for document in (ROOT / "plugins" / package / "skills").glob("*/SKILL.md")
        }
        skills = repo / ".agents/skills"
        self.assertCountEqual([entry.name for entry in skills.iterdir()], expected)
        for name, source in expected.items():
            self.assertEqual((skills / name / "SKILL.md").read_bytes(), source.read_bytes())
            for client in (".claude", ".cursor"):
                link = repo / client / "skills" / name
                self.assertEqual(os.readlink(link), f"../../.agents/skills/{name}")
        settings = json.loads((repo / ".claude/settings.json").read_text(encoding="utf-8"))
        self.assertEqual(set(settings["enabledPlugins"]), {f"{pkg}@{MARKET}" for pkg in packages})

    def test_caliber_android_and_campps_android_receive_expected_android_skills(self):
        android = [self.checkout(slug.split("/")[1]) for slug in ANDROID_REPOS]
        outsider = self.checkout("campps-ios")
        self.install("vendor-android")
        for repo in android:
            with self.subTest(repo=repo.name):
                self.assert_placed(repo, ("vendor-android",))
                upgrade = repo / ".agents/skills/agp-9-upgrade"
                self.assertEqual(frontmatter(upgrade / "SKILL.md")["disable-model-invocation"], "true")
                self.assertNotIn(
                    "disable-model-invocation",
                    frontmatter(repo / ".agents/skills/wear-compose-m3/SKILL.md"),
                )
                self.assertTrue((upgrade / "references/recipes.md").is_file())
        # The Android pack is selected alone, so an Apple checkout receives nothing.
        self.assertFalse((outsider / ".agents").exists())

    def test_apple_and_garmin_checkouts_receive_their_own_packs(self):
        apple = self.checkout("caliber-apple")
        garmin = self.checkout("caliber-garmin-connectiq")
        android = self.checkout("caliber-android")
        self.install("vendor-apple-swift", "vendor-apple-app-intents", GARMIN)
        self.assert_placed(apple, ("vendor-apple-app-intents", "vendor-apple-swift"))
        self.assert_placed(garmin, (GARMIN,))
        self.assertFalse((android / ".agents").exists())
        placed = garmin / ".agents/skills/connectiq-monkeyc/scripts/check_connectiq_build.py"
        self.assertEqual(placed.read_bytes(), CHECKER.read_bytes())
        self.assertTrue(os.access(placed, os.X_OK))
        # The command the skill tells an agent to run works from the checkout.
        (garmin / "manifest.xml").write_text(manifest(), encoding="utf-8")
        (garmin / "monkey.jungle").write_text("project.manifest = manifest.xml\n", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, ".agents/skills/connectiq-monkeyc/scripts/check_connectiq_build.py",
             "--project", ".", "--manifest-only"],
            cwd=garmin, capture_output=True, text=True, check=False,
        )  # fmt: skip
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("passed", result.stdout)

    def test_the_garmin_skill_is_concise_and_credits_its_source(self):
        document = ROOT / "plugins" / GARMIN / "skills/connectiq-monkeyc/SKILL.md"
        text = document.read_text(encoding="utf-8")
        self.assertLessEqual(len(text.splitlines()), 220)
        self.assertLessEqual(len(frontmatter(document)["description"]), 250)
        self.assertEqual(port_config.package_target_repos(ROOT, GARMIN),
                         ("infiquetra/caliber-garmin-connectiq",))
        self.assertTrue(port_config.load(GARMIN, ROOT).is_authored)
        notice = (ROOT / "plugins" / GARMIN / "NOTICE").read_text(encoding="utf-8")
        for needle in ("TheoInTech/monkey-c-garmin", "MIT License", "Copyright (c) 2026 TheoInTech"):
            self.assertIn(needle, notice)
        # Every permission the skill names is one the checker knows.
        named = re.findall(r"`([A-Z][A-Za-z]+)`", text.split("Permissions are", 1)[1].split("\n")[0])
        self.assertGreater(len(named), 5)
        self.assertLessEqual(set(named), set(checker.KNOWN_PERMISSIONS))


class ConnectIqCheckerTests(unittest.TestCase):
    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.project / "monkey.jungle").write_text("project.manifest = manifest.xml\n")

    def check(self, text, *arguments, raw=None):
        path = self.project / "manifest.xml"
        path.write_bytes(raw if raw is not None else text.encode("utf-8"))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = checker.main(["--project", str(self.project), "--json", *arguments])
        return code, (json.loads(out.getvalue()) if out.getvalue() else {}), err.getvalue()

    def assert_error(self, text, needle, *arguments):
        code, report, _ = self.check(text, "--manifest-only", *arguments)
        self.assertEqual(code, 1, report)
        self.assertFalse(report["ok"])
        self.assertTrue(any(needle in error for error in report["errors"]), report["errors"])
        return report

    def test_check_connectiq_build_validates_manifest_xml_and_rejects_xxe_or_invalid_min_api_level(
        self,
    ):
        code, report, _ = self.check(manifest(), "--manifest-only")
        self.assertEqual(code, 0, report)
        self.assertEqual((report["errors"], report["warnings"]), ([], []))
        self.assertEqual(
            report["application"],
            {
                "id": "0f8fad5b-d9cb-469f-a165-70867728950e",
                "type": "watchface",
                "min_api_level": "3.2.0",
                "products": ["fenix7", "venu3"],
                "permissions": ["Communications"],
            },
        )
        self.assertEqual(report["compiler"], {"status": "not-requested"})

        for level in ("3", "3.2", "3.2.0-beta", "latest", "v3.2.0", " 3.2.0", ""):
            with self.subTest(level=level):
                self.assert_error(manifest(f'minApiLevel="{level}"'), "minApiLevel")
        self.assert_error(manifest(""), "missing the minApiLevel")
        self.assert_error(
            manifest('minApiLevel="3.2.0" minSdkVersion="3.2.0"'), "both minApiLevel"
        )
        # The older attribute name still builds, so it is a warning.
        code, report, _ = self.check(manifest('minSdkVersion="3.1.0"'), "--manifest-only")
        self.assertEqual(code, 0, report)
        self.assertIn("minSdkVersion", report["warnings"][0])

        # A document type or an entity is refused before the parser sees it.
        declaration = '<?xml version="1.0"?>\n'
        body = manifest().split("?>\n", 1)[1]
        payloads = {
            "external entity": declaration
            + '<!DOCTYPE iq:manifest [<!ENTITY xxe SYSTEM "file:///etc/hostname">]>\n'
            + body.replace("ExampleApp", "&xxe;"),
            "lowercase doctype": declaration + "<!doctype iq:manifest>\n" + body,
            "entity expansion": declaration
            + '<!DOCTYPE m [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>\n'
            + body.replace("ExampleApp", "&b;"),
            "spaced declaration": declaration + "<! ENTITY a 'b'>\n" + body,
        }
        for label, payload in payloads.items():
            with self.subTest(payload=label):
                with patch.object(checker.ElementTree, "fromstring") as parse:
                    report = self.assert_error(payload, "refused without parsing")
                parse.assert_not_called()
                self.assertEqual(report["application"], {})
        # An encoding the declaration scan cannot read is refused outright.
        for encoding in ("utf-16", "utf-32"):
            with self.subTest(encoding=encoding):
                code, _, err = self.check("", "--manifest-only", raw=payloads["external entity"].encode(encoding))
                self.assertEqual(code, 2)
                self.assertIn("only UTF-8", err)
        code, _, err = self.check(
            manifest().replace('encoding="UTF-8"', 'encoding="ISO-8859-1"'), "--manifest-only"
        )
        self.assertEqual((code, "only UTF-8" in err), (2, True))

    def test_products_and_permissions_are_checked_for_shape(self):
        self.assert_error(manifest(products=""), "lists no iq:product")
        self.assert_error(manifest(products='<iq:product id="Fenix 7"/>'), "not a device id")
        self.assert_error(
            manifest(products='<iq:product id="fenix7"/><iq:product id="fenix7"/>'),
            "listed more than once",
        )
        wrong_element = manifest().replace("iq:products", "iq:devices")
        self.assert_error(wrong_element, "iq:devices is not a manifest element")
        for malformed in ("communications", "", "Fit Contributor", "Sensor;History"):
            with self.subTest(permission=malformed):
                self.assert_error(
                    manifest(permissions=f'<iq:uses-permission id="{malformed}"/>'),
                    "not a permission name",
                )
        twice = '<iq:uses-permission id="Sensor"/><iq:uses-permission id="Sensor"/>'
        self.assert_error(manifest(permissions=twice), "listed more than once")
        # Well-formed but unknown: Garmin may have added it, so it only warns.
        code, report, _ = self.check(
            manifest(permissions='<iq:uses-permission id="Comunications"/>'), "--manifest-only"
        )
        self.assertEqual(code, 0, report)
        self.assertIn("'Comunications'", report["warnings"][0])
        for known in checker.KNOWN_PERMISSIONS:
            self.assertRegex(known, checker.PERMISSION_ID)

    def test_the_document_must_be_an_application_manifest(self):
        self.assert_error("<iq:manifest>", "not well-formed")
        self.assert_error(
            manifest().replace("http://www.garmin.com/xml/connectiq", "http://example.invalid/iq"),
            "root element is not iq:manifest",
        )
        barrel = (
            '<iq:manifest version="3" xmlns:iq="http://www.garmin.com/xml/connectiq">'
            '<iq:barrel id="f4bbc560befb4981aed4aaa8b491ae1b" module="Example" version="0.0.0"/>'
            "</iq:manifest>"
        )
        self.assert_error(barrel, "found a barrel manifest")
        self.assert_error(manifest().replace('entry="ExampleApp"', ""), "missing the entry")
        self.assert_error(manifest().replace("0f8fad5b-d9cb", "not-a-uuid"), "is not a UUID")
        code, report, _ = self.check(manifest().replace("watchface", "watch-face"), "--manifest-only")
        self.assertEqual(code, 0)
        self.assertIn("'watch-face'", report["warnings"][0])
        (self.project / "manifest.xml").unlink()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(checker.main(["--project", str(self.project)]), 2)
        self.assertIn("manifest.xml", err.getvalue())

    def test_child_elements_must_be_the_exact_connect_iq_elements(self):
        # A misnamed entry is one the build ignores, so it is never counted.
        report = self.assert_error(
            manifest(products='<iq:product id="fenix7"/><iq:device id="venu3"/>'),
            "iq:products contains iq:device; only iq:product elements belong there",
        )
        self.assertEqual(report["application"]["products"], ["fenix7"])
        report = self.assert_error(
            manifest(products='<iq:products id="fenix7"/>'), "iq:products contains iq:products"
        )
        self.assertEqual(report["application"]["products"], [])
        self.assertTrue(any("lists no iq:product" in error for error in report["errors"]))
        # The right name outside the Connect IQ namespace is still the wrong element.
        unqualified = manifest(products='<product id="fenix7"/>')
        self.assert_error(unqualified, "product (outside the Connect IQ namespace)")
        foreign = manifest(products='<x:product xmlns:x="http://example.invalid/iq" id="fenix7"/>')
        self.assert_error(foreign, "lists no iq:product")

        report = self.assert_error(
            manifest(permissions='<iq:permission id="Sensor"/><iq:uses-permission id="Fit"/>'),
            "iq:permissions contains iq:permission; only iq:uses-permission elements belong there",
        )
        self.assertEqual(report["application"]["permissions"], ["Fit"])
        self.assert_error(
            manifest(permissions='<uses-permission id="Sensor"/>'),
            "uses-permission (outside the Connect IQ namespace)",
        )
        # Comments between entries are not elements and change nothing.
        commented = manifest(
            products='<!-- round --><iq:product id="fenix7"/>',
            permissions='<!-- none needed -->',
        )
        code, report, _ = self.check(commented, "--manifest-only")
        self.assertEqual((code, report["errors"]), (0, []))
        self.assertEqual(report["application"]["products"], ["fenix7"])

    def jungle(self, text):
        (self.project / "monkey.jungle").write_text(text, encoding="utf-8")

    def test_the_jungle_must_build_the_manifest_that_was_checked(self):
        (self.project / "other.xml").write_text(manifest(), encoding="utf-8")
        key = self.project / "developer_key.der"
        mismatches = {
            "another file": "project.manifest = other.xml\n",
            "a later line names another file": (
                "project.manifest = manifest.xml\nproject.manifest = other.xml\n"
            ),
            "an earlier line names another file": (
                "project.manifest = other.xml\nproject.manifest = manifest.xml\n"
            ),
            "another letter case": "Project.Manifest=other.xml\n",
            "indented, with Windows line endings": "base.sourcePath = source\r\n  project.manifest = other.xml\r\n",
            "a missing file": "project.manifest = gone/manifest.xml\n",
            "a variable reference": "project.manifest = $(base.dir)/manifest.xml\n",
            "no value": "project.manifest =\n",
            "an absolute path": f"project.manifest = {self.project / 'other.xml'}\n",
        }
        for label, text in mismatches.items():
            with self.subTest(jungle=label):
                self.jungle(text)
                report = self.assert_error(manifest(), "project.manifest")
                self.assertEqual(len(report["errors"]), 1, report["errors"])
                # The compiler is never started for a manifest that was not validated.
                compiler = "/opt/connectiq/bin/monkeyc"
                with patch.object(checker.shutil, "which", return_value=compiler):
                    with patch.object(checker.subprocess, "run") as run:
                        code, report, _ = self.check(manifest(), "--developer-key", str(key))
                run.assert_not_called()
                self.assertEqual((code, report["compiler"]["status"]), (1, "skipped"))
                self.assertIn("jungle file has errors", report["compiler"]["reason"])

        matches = {
            "the default name": "base.sourcePath = source\n",
            "stated": "project.manifest = manifest.xml\n",
            "stated twice, the same": "project.manifest = manifest.xml\nproject.manifest=./manifest.xml\n",
            "an absolute path": f"project.manifest = {self.project / 'manifest.xml'}\n",
            "a commented line names another": "# project.manifest = other.xml\nproject.manifest = manifest.xml\n",
        }
        for label, text in matches.items():
            with self.subTest(jungle=label):
                self.jungle(text)
                code, report, _ = self.check(manifest(), "--manifest-only")
                self.assertEqual((code, report["errors"], report["warnings"]), (0, [], []))

    def test_a_manifest_named_on_the_command_line_must_be_the_one_the_project_builds(self):
        # The project's jungle names no manifest, so it builds its own manifest.xml.
        self.jungle("base.sourcePath = source\n")
        (self.project / "manifest.xml").write_text(manifest('minApiLevel="3"'), encoding="utf-8")
        elsewhere = self.project / "variant"
        elsewhere.mkdir()
        other = elsewhere / "manifest.xml"
        other.write_text(manifest(), encoding="utf-8")

        def run(*arguments):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = checker.main(["--json", *arguments])
            return code, json.loads(out.getvalue())

        # Valid on its own, with no jungle beside it: nothing to compare against.
        code, report = run("--manifest", str(other), "--manifest-only")
        self.assertEqual((code, report["errors"]), (0, []))
        self.assertIn("monkey.jungle was not found", report["warnings"][0])
        # Named together with the project, it is not what the project builds.
        with patch.object(checker.shutil, "which", return_value="/opt/connectiq/bin/monkeyc"):
            with patch.object(checker.subprocess, "run") as compiler:
                code, report = run(
                    "--project", str(self.project), "--manifest", str(other),
                    "--developer-key", str(self.project / "developer_key.der"),
                )  # fmt: skip
        compiler.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("does not state project.manifest, so it builds", report["errors"][0])
        self.assertIn(str(other.resolve()), report["errors"][0])
        # A jungle that cannot be read cannot be shown to build this manifest.
        (self.project / "monkey.jungle").write_bytes(b"\xff\xfeproject.manifest")
        (self.project / "manifest.xml").write_text(manifest(), encoding="utf-8")
        code, report = run("--project", str(self.project), "--manifest-only")
        self.assertEqual(code, 1)
        self.assertIn("monkey.jungle could not be read", report["errors"][0])

    def test_a_missing_sdk_fails_only_when_the_sdk_is_required(self):
        with patch.object(checker.shutil, "which", return_value=None):
            code, report, _ = self.check(manifest())
            self.assertEqual(code, 0, report)
            self.assertEqual(report["compiler"]["status"], "skipped")
            self.assertIn("monkeyc is not on PATH", report["compiler"]["reason"])
            code, report, _ = self.check(manifest(), "--require-sdk")
            self.assertEqual(code, 1, report)
            self.assertIn("--require-sdk", report["errors"][0])
        # Installed, but with no key to sign with: still a skip, not a pass.
        with patch.object(checker.shutil, "which", return_value="/opt/connectiq/bin/monkeyc"):
            with patch.dict(os.environ, {}, clear=False) as environment:
                environment.pop(checker.DEVELOPER_KEY_VARIABLE, None)
                with patch.object(checker.subprocess, "run") as run:
                    code, report, _ = self.check(manifest(), "--require-sdk")
        run.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("developer key", report["compiler"]["reason"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
            checker.main(["--manifest-only", "--require-sdk"])
        self.assertEqual(stop.exception.code, 2)

    def test_an_installed_sdk_is_run_at_the_strict_type_check_level(self):
        key = self.project / "developer_key.der"
        for returncode, status, expected in ((0, "passed", 0), (1, "failed", 1)):
            with self.subTest(returncode=returncode):
                completed = subprocess.CompletedProcess([], returncode, "ERROR: type\n", "")
                with patch.object(checker.shutil, "which", return_value="/opt/connectiq/bin/monkeyc"):
                    with patch.object(checker.subprocess, "run", return_value=completed) as run:
                        code, report, _ = self.check(manifest(), "--developer-key", str(key))
                self.assertEqual(code, expected, report)
                self.assertEqual(report["compiler"]["status"], status)
                command = run.call_args.args[0]
                self.assertEqual(command[0], "/opt/connectiq/bin/monkeyc")
                options = dict(zip(command[1::2], command[2::2]))
                self.assertEqual(options["-l"], "3")
                # The first listed product is the default device.
                self.assertEqual(options["-d"], "fenix7")
                self.assertEqual(options["-f"], str(self.project / "monkey.jungle"))
                self.assertEqual(options["-y"], str(key))
                # The build output never lands in the project.
                self.assertNotIn(self.project, Path(options["-o"]).parents)
                self.assertEqual(sorted(p.name for p in self.project.iterdir()),
                                 ["manifest.xml", "monkey.jungle"])
        # An invalid manifest never reaches the compiler.
        with patch.object(checker.shutil, "which", return_value="/opt/connectiq/bin/monkeyc"):
            with patch.object(checker.subprocess, "run") as run:
                code, report, _ = self.check(manifest('minApiLevel="3"'), "--developer-key", str(key))
        run.assert_not_called()
        self.assertEqual((code, report["compiler"]["status"]), (1, "skipped"))

    def test_the_checker_answers_help_as_a_script(self):
        result = subprocess.run(
            [sys.executable, str(CHECKER), "--help"], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for option in ("--manifest-only", "--require-sdk", "--json"):
            self.assertIn(option, result.stdout)


class XcodeAgentDocsTests(unittest.TestCase):
    GUIDES = {
        "SwiftConcurrency-415.md": "# Concurrency\nMock guide text.\n",
        "WidgetKitTimelines-415.md": "# Widgets\nMock guide text.\n",
    }

    def setUp(self):
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.xcode = self.scratch / "Mock Xcode.app"
        self.docs = self.xcode / (
            "Contents/PlugIns/IDEIntelligenceChat.framework/Versions/A/Resources"
            "/AdditionalDocumentation"
        )
        self.docs.mkdir(parents=True)
        for name, text in self.GUIDES.items():
            (self.docs / name).write_text(text, encoding="utf-8")
        # What must never be copied: another file type, a nested file, and a
        # link that leads out of the bundle.
        (self.docs / "notes.txt").write_text("not a guide\n")
        (self.docs / "nested").mkdir()
        (self.docs / "nested/Inner-415.md").write_text("nested\n")
        outside = self.scratch / "outside-415.md"
        outside.write_text("outside the bundle\n")
        (self.docs / "Linked-415.md").symlink_to(outside)
        self.out = self.scratch / "cache/xcode-agent-docs"

    def run_sync(self, *arguments, out=None):
        return subprocess.run(
            [sys.executable, str(XCODE_SYNC), "--xcode-app", str(self.xcode),
             "--out", str(out if out is not None else self.out), *arguments],
            capture_output=True, text=True, check=False,
        )  # fmt: skip

    def cached(self):
        return sorted(path.name for path in self.out.iterdir())

    def test_sync_xcode_agent_docs_extracts_mock_xcode_bundle_without_touching_repo_tree(self):
        # A dry run and a check write nothing at all.
        dry = self.run_sync("--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("would write: SwiftConcurrency-415.md", dry.stdout)
        self.assertEqual(self.run_sync("--check").returncode, 1)
        self.assertFalse(self.out.parent.exists())

        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.cached(), [*sorted(self.GUIDES), "index.json"])
        for name, text in self.GUIDES.items():
            self.assertEqual((self.out / name).read_text(encoding="utf-8"), text)
        index = json.loads((self.out / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(
            index["files"],
            {name: hashlib.sha256(text.encode()).hexdigest() for name, text in self.GUIDES.items()},
        )
        # The index carries no path from the machine it was written on.
        self.assertNotIn(str(self.scratch), json.dumps(index))
        self.assertEqual(self.run_sync("--check").returncode, 0)
        self.assertIn("0 written", self.run_sync().stdout)

        # Xcode drops one guide and changes another; the operator adds a note.
        (self.docs / "WidgetKitTimelines-415.md").unlink()
        (self.docs / "SwiftConcurrency-415.md").write_text("# Concurrency\nRevised.\n")
        (self.out / "my-notes.md").write_text("mine\n")
        check = self.run_sync("--check")
        self.assertEqual(check.returncode, 1)
        self.assertIn("stale: WidgetKitTimelines-415.md", check.stdout)
        self.assertEqual(self.run_sync().returncode, 0)
        self.assertEqual(self.cached(), ["SwiftConcurrency-415.md", "index.json", "my-notes.md"])
        self.assertIn("Revised", (self.out / "SwiftConcurrency-415.md").read_text())
        self.assertEqual(self.run_sync("--check").returncode, 0)

        # Nothing of the bundle reached the repository.
        for name in (*self.GUIDES, "Linked-415.md", "Inner-415.md"):
            self.assertEqual(list(ROOT.rglob(name)), [])

    def test_a_link_planted_in_the_cache_cannot_redirect_a_write(self):
        outside = self.scratch / "outside-the-cache.txt"
        outside.write_text("untouched\n")
        self.out.mkdir(parents=True)
        # Every name an earlier version used for its temporary file, and the
        # index's own, each planted as a link out of the cache.
        planted = [self.out / f".{name}.tmp" for name in (*self.GUIDES, "index.json")]
        for link in planted:
            link.symlink_to(outside)
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(outside.read_text(), "untouched\n")
        for link in planted:
            self.assertTrue(link.is_symlink())
        for name, text in self.GUIDES.items():
            written = self.out / name
            self.assertFalse(written.is_symlink())
            self.assertEqual(written.read_text(encoding="utf-8"), text)
            self.assertEqual(written.stat().st_mode & 0o777, 0o644)
        # No temporary file is left behind.
        self.assertEqual([p.name for p in self.out.iterdir() if p.name.startswith(".sync-")], [])

    def test_a_file_this_script_did_not_write_is_never_overwritten(self):
        name = "SwiftConcurrency-415.md"
        self.out.mkdir(parents=True)
        mine = self.out / name
        mine.write_text("my own notes, not Apple's guide\n")
        for mode in ((), ("--dry-run",), ("--check",)):
            with self.subTest(mode=mode):
                result = self.run_sync(*mode)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(f"already holds {name}, which this script did not write", result.stderr)
                # Refused before the first write: no other guide, no record.
                self.assertEqual(self.cached(), [name])
                self.assertEqual(mine.read_text(), "my own notes, not Apple's guide\n")

        # A link or a directory standing at a guide's name is refused as well.
        outside = self.scratch / "outside-the-cache.txt"
        outside.write_text("untouched\n")
        for label, place in (
            ("link", lambda: mine.symlink_to(outside)),
            ("directory", lambda: mine.mkdir()),
        ):
            with self.subTest(colliding=label):
                if mine.is_dir() and not mine.is_symlink():
                    mine.rmdir()
                else:
                    mine.unlink()
                place()
                result = self.run_sync()
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("not a regular file", result.stderr)
                self.assertEqual(self.cached(), [name])
                self.assertEqual(outside.read_text(), "untouched\n")
        mine.rmdir()

        # The same bytes as the guide are nothing to overwrite: adopted and recorded.
        mine.write_text(self.GUIDES[name], encoding="utf-8")
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        index = json.loads((self.out / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(index["files"]), sorted(self.GUIDES))
        # Recorded now, so a later change to it is this script's to repair.
        mine.write_text("edited after the sync\n")
        self.assertEqual(self.run_sync("--check").returncode, 1)
        self.assertEqual(self.run_sync().returncode, 0)
        self.assertEqual(mine.read_text(encoding="utf-8"), self.GUIDES[name])

    def test_an_index_this_script_did_not_write_is_refused(self):
        self.out.mkdir(parents=True)
        index = self.out / "index.json"
        ours = {
            "schema_version": "1",
            "source": (
                "Contents/PlugIns/IDEIntelligenceChat.framework/Versions/A/Resources"
                "/AdditionalDocumentation"
            ),
            "files": {},
        }
        foreign = {
            "another tool's index": json.dumps({"pages": ["a.md"]}),
            "not JSON": "{not json",
            "a list": "[]",
            "another schema version": json.dumps({**ours, "schema_version": "2"}),
            "another source": json.dumps({**ours, "source": "elsewhere"}),
            "files is a list": json.dumps({**ours, "files": ["SwiftConcurrency-415.md"]}),
            "a name with a directory": json.dumps({**ours, "files": {"../x.md": "0" * 64}}),
            "a name that is not a guide": json.dumps({**ours, "files": {"notes.txt": "0" * 64}}),
            "a digest that is not text": json.dumps({**ours, "files": {"a.md": 1}}),
        }
        for label, text in foreign.items():
            with self.subTest(index=label):
                index.write_text(text, encoding="utf-8")
                for mode in ((), ("--dry-run",), ("--check",)):
                    result = self.run_sync(*mode)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("not an ownership record this script wrote", result.stderr)
                self.assertEqual(index.read_text(encoding="utf-8"), text)
                self.assertEqual(self.cached(), ["index.json"])
        index.unlink()
        outside = self.scratch / "outside-index.json"
        outside.write_text(json.dumps(ours), encoding="utf-8")
        index.symlink_to(outside)
        self.assertEqual(self.run_sync().returncode, 2)
        self.assertEqual(json.loads(outside.read_text(encoding="utf-8")), ours)
        index.unlink()

        # A record of ours that names a file the bundle no longer ships removes
        # that file only; a record cannot make the script remove anything else.
        (self.out / "Retired-415.md").write_text("an old guide\n")
        (self.out / "keep.md").write_text("mine\n")
        index.write_text(json.dumps({**ours, "files": {"Retired-415.md": "0" * 64}}))
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.cached(), [*sorted(self.GUIDES), "index.json", "keep.md"])

    def test_an_output_path_inside_a_checkout_is_refused_and_writes_nothing(self):
        inside = ROOT / "build-415-xcode-agent-docs"
        link = self.scratch / "looks-outside"
        link.symlink_to(ROOT / "docs")
        other = self.scratch / "product"
        (other / ".git").mkdir(parents=True)
        worktree = self.scratch / "linked-worktree"
        worktree.mkdir()
        (worktree / ".git").write_text("gitdir: /nowhere\n")
        for out in (inside, ROOT, link / "xcode", other / "docs/xcode", worktree):
            with self.subTest(out=str(out)):
                for mode in ((), ("--dry-run",), ("--check",)):
                    result = self.run_sync(*mode, out=out)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("is inside", result.stderr)
        self.assertFalse(inside.exists())
        self.assertFalse((ROOT / "docs/xcode").exists())
        self.assertFalse((other / "docs").exists())
        self.assertEqual(sorted(p.name for p in worktree.iterdir()), [".git"])

    def test_a_missing_bundle_and_the_help_text(self):
        empty = self.scratch / "No Xcode.app"
        result = subprocess.run(
            [sys.executable, str(XCODE_SYNC), "--xcode-app", str(empty), "--out", str(self.out)],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        self.assertEqual(result.returncode, 1)
        self.assertIn("no agent guides found", result.stderr)
        self.assertFalse(self.out.exists())
        result = subprocess.run(
            [sys.executable, str(XCODE_SYNC), "--help"], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for option in ("--xcode-app", "--out", "--dry-run", "--check"):
            self.assertIn(option, result.stdout)
        both = self.run_sync("--dry-run", "--check")
        self.assertEqual(both.returncode, 2)


if __name__ == "__main__":
    unittest.main()
