"""Tests for synchronizing the portable UniFi package from a pinned upstream revision.

Written as unittest against temporary directories, matching
``tests/test_bundle_fleet_module.py``, so the repository's dependency-free
baseline job runs them. Two kinds of test live here.

Fixture tests build a small synthetic upstream git checkout and synchronize from
it, which is how the classification rules, the refusals, and the idempotence
guarantee are exercised without depending on any particular clone being present.

Shipped-tree tests assert against the package this repository actually carries:
its manifest, its skill frontmatter, and its clients' command surface. The
parser-to-parser comparison against the upstream client runs wherever a Claude
checkout is reachable and is skipped elsewhere; the byte-identity that makes the
comparison redundant is verified unconditionally by ``check_repo.py`` against
the provenance manifest.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_repo  # noqa: E402
import port_config  # noqa: E402
import sync_vendor_source as svs  # noqa: E402


def _synthetic_derived_unifi() -> port_config.PortConfig:
    """A derived descriptor the synchronizer tests can load.

    The shipped UniFi package is authored, and ``load_config`` refuses an
    authored descriptor. These tests exercise synchronization, so they carry
    the historical custody table themselves. The repository URL is inert.
    ``tests/fixtures/unifi.json`` is that table.
    """
    fixture = ROOT / "tests" / "fixtures" / "unifi.json"
    document = json.loads(fixture.read_text(encoding="utf-8"))
    return port_config.parse(document, root=ROOT, path=fixture)


CONFIG = _synthetic_derived_unifi()


def variant_config(**custody_overrides: object) -> "port_config.PortConfig":
    """The committed descriptor with one custody class replaced.

    Built through `port_config.parse` rather than by mutating the loaded object,
    so a variant that the validator would reject -- a path claimed twice, a
    traversing path -- fails to construct here exactly as it would on disk. This
    is what replaced patching a module constant: the custody table is data now,
    and a test that wants a different table asks for a different descriptor.
    """
    custody = {
        field: list(getattr(CONFIG.custody, field)) for field in port_config.CUSTODY_FIELDS
    }
    custody.update({key: list(value) for key, value in custody_overrides.items()})  # type: ignore[arg-type]
    # Descriptor schema version 3 states the transform rule per entry, so the
    # serialized table carries objects, not the bare paths the loaded table
    # exposes for its consumers.
    custody["entrypoint_transforms"] = [
        {"path": path, "rule": CONFIG.custody.entrypoint_rules[path]}
        for path in custody["entrypoint_transforms"]
    ]
    source = {
        "repository": CONFIG.source.repository,
        "package_path": CONFIG.source.package_path,
    }
    if CONFIG.source.manifest_path is not None:
        source["manifest_path"] = CONFIG.source.manifest_path
    if CONFIG.source.client_extension_dir is not None:
        source["client_extension_dir"] = CONFIG.source.client_extension_dir
    return port_config.parse(
        {
            "schema_version": port_config.SCHEMA_VERSION,
            "package": CONFIG.name,
            "package_root": CONFIG.package_root,
            "package_manifest": CONFIG.package_manifest,
            "source": source,
            "custody": custody,
            "assessment": {
                "credential_prefixes": list(CONFIG.assessment.credential_prefixes),
                "package_scripts": list(CONFIG.assessment.package_scripts),
                "mutating_operations": sorted(CONFIG.assessment.mutating_operations),
                "entrypoints": list(CONFIG.assessment.entrypoints),
                "skill_units": list(CONFIG.assessment.skill_units),
                "declared_none": list(CONFIG.assessment.declared_none),
            },
            "provenance": {
                "notes": list(CONFIG.notes),
                "dropped_reason": CONFIG.dropped_reason,
            },
        },
        root=CONFIG.root,
        path=CONFIG.path,
    )


# The corrected upstream revision this pilot synchronizes from. Requirement R3
# forbids pinning 995a475b, the revision before the documentation repair and the
# topology relocation landed, because synchronizing from it would re-import the
# defects that repair removed. The constant is pinned here on purpose: moving
# the pin is a deliberate act that has to change a test, not a silent drift.
#
# It has moved twice. First from 0eb1fe04 to its immediate child, when Fleet
# Core 0.25.1 repaired RFC 7231 `Retry-After` HTTP-date handling in the shared
# backoff primitive. The upstream `plugins/unifi` subtree is byte-identical
# across that step, so re-synchronizing changed no UniFi byte; the pin moved so
# that one revision names the corrected state of the whole port rather than two.
#
# Then from ed72f439 to 0d81dd9a, UniFi 2.0.1, which repaired the caller half of
# the same defect: both clients converted the raw `Retry-After` header with
# `int()` before raising, so a primitive that had learned to read the HTTP-date
# form never received one. That move does change UniFi bytes -- both client
# entrypoints and the upstream changelog -- so the `resolve-bundled-fleet-module`
# transform is re-applied over new source bytes and records new digests.
#
# Then from 0d81dd9a to c835f91d, UniFi 2.0.2, which closed a skew between the
# two halves of this one package. The Claude-path loader shipped here was pinned
# to site-profile schema 1.0 while the portable half advanced its own contract to
# 1.1, so an operator authoring the 1.1 document the package documents had it
# rejected by their own integration, and a credential pasted into a free-text
# value was refused on one path and accepted on the other. That move changes the
# byte-copied loader and the upstream changelog.
#
# Then from c835f91d to 769d06f1, UniFi 2.0.3, which repaired the credential-value
# rule in both directions. The previous repair had replaced a one-token window
# with a two-token window: a placeholder in the second slot consumed the window,
# so a credential in the third was never examined, and grading the first token
# unconditionally rejected ordinary prose, because entropy per character cannot
# separate `rotation` from `hunter2`. That move changes the byte-copied loader
# again, along with the upstream changelog.
CORRECTED_REVISION = "818fd6843e51a9126752061a834db9dead28f72b"
FORBIDDEN_REVISION_PREFIX = "995a475b"

#: A client actually reaching for the dropped shim, as opposed to a comment
#: naming the shim the rewrite replaced. The rewritten block keeps that comment
#: on purpose: it is the sentence that stops a later reader putting the import
#: back, so the guard has to match code rather than the whole file.
SHIM_USE = re.compile(r"^[ \t]*(?:import|from)[ \t]+fleet_commons_shim\b|fleet_commons_shim[ \t]*\.", re.MULTILINE)

NETWORK_RESOURCE_GROUPS = 12
NETWORK_ACTIONS = 52
PROTECT_RESOURCE_GROUPS = 6
PROTECT_ACTIONS = 21


# --- synthetic upstream checkout ----------------------------------------------


FIXTURE_MANIFEST = json.dumps({"name": "unifi", "version": "9.9.9"}, indent=2) + "\n"

# The upstream module-scope block both clients carry at the pinned commit. The
# fixture reproduces it verbatim because it is the input the
# `resolve-bundled-fleet-module` transform is defined over: a fixture client
# without it would exercise the classification bookkeeping and none of the
# rewrite that gives the portable package a working entrypoint.
FIXTURE_SHIM_BLOCK = (
    "import sys\n"
    "from pathlib import Path\n"
    "\n"
    "# Shared 429 retry/backoff primitive via fleet-commons (#348).\n"
    "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
    "import fleet_commons_shim  # noqa: E402  (after the sys.path shim, by design)\n"
    "\n"
    '_retry_backoff = fleet_commons_shim.load("retry_backoff")\n'
)

FIXTURE_NETWORK_CLIENT = FIXTURE_SHIM_BLOCK + "NETWORK = 1\n"
FIXTURE_PROTECT_CLIENT = FIXTURE_SHIM_BLOCK + "PROTECT = 1\n"

FIXTURE_SOURCE: dict[str, str] = {
    ".claude-plugin/plugin.json": FIXTURE_MANIFEST,
    "README.md": "# fixture readme\n",
    "CHANGELOG.md": "# fixture changelog\n",
    "commands/unifi.md": "fixture command\n",
    "agents/unifi-network-ops.md": "fixture agent\n",
    "skills/unifi-network/SKILL.md": "---\nname: unifi-network\ndescription: fixture\n---\n",
    "skills/unifi-network/references/udm-api-endpoints.md": "fixture network reference\n",
    "skills/unifi-network/scripts/unifi_network_client.py": FIXTURE_NETWORK_CLIENT,
    "skills/unifi-network/scripts/site_profile_loader.py": "LOADER = 1\n",
    "skills/unifi-network/scripts/fleet_commons_shim.py": "SHIM = 1\n",
    "skills/unifi-protect/SKILL.md": "---\nname: unifi-protect\ndescription: fixture\n---\n",
    "skills/unifi-protect/references/protect-api-endpoints.md": "fixture protect reference\n",
    "skills/unifi-protect/scripts/unifi_protect_client.py": FIXTURE_PROTECT_CLIENT,
    "skills/unifi-protect/scripts/fleet_commons_shim.py": "SHIM = 1\n",
}


#: A stand-in for the site-neutral README this repository authors for the
#: portable package. Its only requirement is that it is not the upstream text:
#: every assertion below is that synchronization leaves these bytes alone.
PORTABLE_README = (
    "# portable fixture readme\n"
    "\n"
    "Describes the portable package, not the source plugin.\n"
)


def git(source: Path, *arguments: str) -> str:
    environment = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    completed = subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        ],
        capture_output=True,
        check=True,
        env=environment,
    )
    return completed.stdout.decode("utf-8")


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def bundle_beside(client: Path, module: str = "retry_backoff") -> str:
    """The package-relative bundle path a rewritten client resolves."""
    return (client.parent / svs.BUNDLE_DIRECTORY_NAME / f"{module}.py").as_posix()


def make_source_checkout(directory: Path, files: dict[str, str] | None = None) -> str:
    """Create a synthetic upstream checkout and return the commit that holds it."""
    directory.mkdir(parents=True, exist_ok=True)
    git(directory, "init", "--quiet")
    for relative, body in (files or FIXTURE_SOURCE).items():
        write(directory / CONFIG.source.package_path / relative, body)
    git(directory, "add", "--all")
    git(directory, "commit", "--quiet", "--message", "fixture upstream package")
    return git(directory, "rev-parse", "HEAD").strip()


def tree_snapshot(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): check_repo.sha256_path(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class SyncFixture(unittest.TestCase):
    """A synthetic upstream checkout plus an empty target repository root."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        base = Path(self._temporary.name)
        self.source = base / "upstream"
        self.target = base / "target"
        (self.target / "plugins" / CONFIG.name).mkdir(parents=True)
        self.commit = make_source_checkout(self.source)

    @property
    def package(self) -> Path:
        return self.target / "plugins" / CONFIG.name

    def synchronize(self, **keywords: object) -> tuple[list[str], str]:
        return svs.synchronize(CONFIG, self.source, self.commit, root=self.target, **keywords)


# --- classification, digests, and idempotence ---------------------------------


class SynchronizedTreeTests(SyncFixture):
    def test_written_tree_matches_the_manifest_digest_for_digest(self) -> None:
        self.synchronize()
        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        recorded = 0
        for entry in manifest["files"]:
            target = self.package / entry["path"]
            self.assertTrue(target.is_file(), f"manifest names a missing file: {entry['path']}")
            if entry["classification"] == check_repo.TARGET_OWNED:
                self.assertNotIn("sha256", entry)
                continue
            recorded += 1
            self.assertEqual(check_repo.sha256_path(target), entry["sha256"], entry["path"])
        self.assertEqual(
            recorded,
            len(CONFIG.custody.byte_copies)
            + len(CONFIG.custody.entrypoint_transforms)
            + len(CONFIG.custody.client_byte_copies)
            + 1,
        )
        self.assertEqual(check_repo.check_provenance_manifests(self.target), [])

    def test_every_path_carries_exactly_one_classification(self) -> None:
        self.synchronize()
        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        paths = [entry["path"] for entry in manifest["files"]]
        self.assertEqual(len(paths), len(set(paths)), "a path appears in more than one entry")
        for entry in manifest["files"]:
            self.assertIn(entry["classification"], check_repo.PATH_CLASSIFICATIONS)
        present = {
            str(path.relative_to(self.package).as_posix())
            for path in self.package.rglob("*")
            if path.is_file() and path.name != "PROVENANCE.json"
        }
        self.assertEqual(
            set(paths), present, "the manifest and the tree disagree on which paths exist"
        )

    def test_every_transform_records_source_output_rule_and_version(self) -> None:
        self.synchronize()
        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        transforms = {
            entry["path"]: entry
            for entry in manifest["files"]
            if entry["classification"] == check_repo.TRANSFORM
        }
        self.assertEqual(
            sorted(transforms),
            sorted([f"{CONFIG.source.client_extension_dir}/plugin.json", *CONFIG.custody.entrypoint_transforms]),
        )
        for path, entry in transforms.items():
            with self.subTest(path=path):
                for field in ("source_sha256", "sha256"):
                    self.assertRegex(entry[field], r"^[0-9a-f]{64}$")
                self.assertTrue(entry["transform_rule"].strip())
                self.assertTrue(entry["transform_version"].strip())

        manifest_entry = transforms[f"{CONFIG.source.client_extension_dir}/plugin.json"]
        self.assertEqual(
            manifest_entry["source_path"], "plugins/unifi/.claude-plugin/plugin.json"
        )
        self.assertEqual(manifest_entry["transform"], svs.MANIFEST_TRANSFORM_NAME)
        self.assertEqual(manifest_entry["transform_version"], svs.MANIFEST_TRANSFORM_VERSION)

        for relative in CONFIG.custody.entrypoint_transforms:
            entry = transforms[relative]
            self.assertEqual(entry["transform"], svs.BUNDLED_TRANSFORM_NAME)
            self.assertEqual(entry["transform_version"], svs.BUNDLED_TRANSFORM_VERSION)
            self.assertNotEqual(
                entry["source_sha256"],
                entry["sha256"],
                "the rewrite changed no byte, so the client still imports the dropped shim",
            )

    def test_rerunning_against_the_same_commit_changes_nothing(self) -> None:
        self.synchronize()
        before = tree_snapshot(self.package)
        written, _ = self.synchronize()
        self.assertEqual(written, [])
        self.assertEqual(tree_snapshot(self.package), before)
        errors, _ = self.synchronize(check_only=True)
        self.assertEqual(errors, [])

    def test_neither_fleet_commons_shim_appears_in_the_output(self) -> None:
        self.synchronize()
        self.assertIn(
            "skills/unifi-network/scripts/fleet_commons_shim.py", CONFIG.custody.dropped_from_source
        )
        self.assertIn(
            "skills/unifi-protect/scripts/fleet_commons_shim.py", CONFIG.custody.dropped_from_source
        )
        found = [str(path) for path in self.package.rglob("fleet_commons_shim.py")]
        self.assertEqual(found, [])
        manifest = (self.package / "PROVENANCE.json").read_text(encoding="utf-8")
        self.assertNotIn('"path": "skills/unifi-network/scripts/fleet_commons_shim.py"', manifest)

    def test_claude_manifest_lands_under_the_client_extension_directory(self) -> None:
        self.synchronize()
        relocated = self.package / CONFIG.source.client_extension_dir / "plugin.json"
        self.assertTrue(relocated.is_file())
        self.assertEqual(relocated.read_text(encoding="utf-8"), FIXTURE_MANIFEST)
        self.assertFalse((self.package / ".claude-plugin").exists())
        # The plugin root belongs to the portable Agent Plugins manifest, and
        # synchronization never writes it, so nothing collides there.
        self.assertFalse((self.package / "plugin.json").exists())

    def test_each_client_resolves_the_bundled_module_instead_of_the_dropped_shim(self) -> None:
        """The defect this transform exists to close.

        The package drops ``fleet_commons_shim`` but the upstream clients import
        it at module scope, so a byte copy of either one raises
        ``ModuleNotFoundError`` before it parses a single argument. After the
        rewrite each client resolves the generated Fleet Core bundle the package
        itself ships.
        """
        self.synchronize()
        expected = (
            "sys.path.insert(0, str(Path(__file__).resolve().parent / "
            f'"{svs.BUNDLE_DIRECTORY_NAME}"))'
        )
        for relative in CONFIG.custody.entrypoint_transforms:
            with self.subTest(client=relative):
                body = (self.package / relative).read_text(encoding="utf-8")
                self.assertIsNone(SHIM_USE.search(body))
                self.assertIn("import retry_backoff as _retry_backoff", body)
                self.assertIn(expected, body)

    def test_resynchronizing_re_applies_the_rule_rather_than_restoring_the_shim(self) -> None:
        """A later synchronization must not silently put the broken import back."""
        self.synchronize()
        relative = CONFIG.custody.entrypoint_transforms[0]
        client = self.package / relative
        transformed = client.read_text(encoding="utf-8")

        client.write_text(FIXTURE_NETWORK_CLIENT, encoding="utf-8")
        errors, _ = self.synchronize(check_only=True)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("does not match its planned output", errors[0])
        self.assertIn(relative, errors[0])

        written, _ = self.synchronize()
        self.assertIn(relative, written)
        self.assertEqual(client.read_text(encoding="utf-8"), transformed)
        self.assertIsNone(SHIM_USE.search(client.read_text(encoding="utf-8")))

    def test_client_custody_files_keep_their_upstream_relative_path(self) -> None:
        self.synchronize()
        for relative in CONFIG.custody.client_byte_copies:
            self.assertTrue(
                (self.package / CONFIG.source.client_extension_dir / relative).is_file(),
                f"client-custody file missing: {relative}",
            )


# --- refusals ------------------------------------------------------------------


class RefusalTests(SyncFixture):
    def test_a_dirty_checkout_is_refused(self) -> None:
        # The witness is a path synchronization actually writes. README.md is
        # target-owned and is never written, so its absence would prove nothing.
        dirtied = self.source / CONFIG.source.package_path / "CHANGELOG.md"
        dirtied.write_text("# edited after the commit\n", encoding="utf-8")
        with self.assertRaises(svs.SyncError) as caught:
            self.synchronize()
        self.assertIn("dirty checkout", str(caught.exception))
        self.assertFalse((self.package / "CHANGELOG.md").exists())

    def test_an_untracked_file_is_not_a_dirty_checkout(self) -> None:
        write(self.source / "scratch.txt", "not tracked\n")
        written, _ = self.synchronize()
        self.assertIn("CHANGELOG.md", written)

    def test_an_unclassified_upstream_path_is_refused(self) -> None:
        write(self.source / CONFIG.source.package_path / "hooks" / "hooks.json", "{}\n")
        git(self.source, "add", "--all")
        git(self.source, "commit", "--quiet", "--message", "add an unclassified path")
        self.commit = git(self.source, "rev-parse", "HEAD").strip()
        with self.assertRaises(svs.SyncError) as caught:
            self.synchronize()
        message = str(caught.exception)
        self.assertIn("no custody assignment", message)
        self.assertIn("plugins/unifi/hooks/hooks.json", message)

    def test_a_client_without_the_rewritable_block_is_refused(self) -> None:
        """A rule that cannot find its input fails loudly instead of shipping a stub.

        Silently leaving the client alone is the failure mode that produced the
        defect in the first place: the package looked synchronized and had no
        working entrypoint.
        """
        source = dict(FIXTURE_SOURCE)
        source["skills/unifi-network/scripts/unifi_network_client.py"] = "NETWORK = 1\n"
        base = Path(self._temporary.name) / "upstream-without-shim"
        commit = make_source_checkout(base, source)
        with self.assertRaises(svs.SyncError) as caught:
            svs.synchronize(CONFIG, base, commit, root=self.target)
        message = str(caught.exception)
        self.assertIn("skills/unifi-network/scripts/unifi_network_client.py", message)
        self.assertIn("found 0", message)
        self.assertFalse(
            (self.package / "CHANGELOG.md").exists(), "the plan wrote before it failed"
        )

    def test_a_client_with_the_block_twice_is_refused(self) -> None:
        source = dict(FIXTURE_SOURCE)
        source["skills/unifi-network/scripts/unifi_network_client.py"] = (
            FIXTURE_NETWORK_CLIENT + "\n" + FIXTURE_SHIM_BLOCK
        )
        base = Path(self._temporary.name) / "upstream-twice"
        commit = make_source_checkout(base, source)
        with self.assertRaises(svs.SyncError) as caught:
            svs.synchronize(CONFIG, base, commit, root=self.target)
        self.assertIn("found 2", str(caught.exception))

    def test_a_missing_commit_is_refused(self) -> None:
        with self.assertRaises(svs.SyncError):
            svs.synchronize(CONFIG, self.source, "0" * 40, root=self.target)

    def test_a_byte_copy_that_differs_from_its_source_fails_and_is_never_a_transform(self) -> None:
        self.synchronize()
        relative = "skills/unifi-network/SKILL.md"
        document = self.package / relative
        document.write_text("# edited downstream\n", encoding="utf-8")
        errors, _ = self.synchronize(check_only=True)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("byte copy diverged from its source", errors[0])
        self.assertIn(relative, errors[0])
        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        entry = next(item for item in manifest["files"] if item["path"] == relative)
        self.assertEqual(entry["classification"], check_repo.BYTE_COPY)
        # A byte copy is repaired by re-copying from the source, never by
        # recording the downstream edit as a derivation.
        written, _ = self.synchronize()
        self.assertIn(relative, written)
        self.assertEqual(
            document.read_text(encoding="utf-8"),
            FIXTURE_SOURCE[relative],
        )

    def test_check_mode_writes_nothing(self) -> None:
        self.synchronize()
        before = tree_snapshot(self.package)
        (self.package / "CHANGELOG.md").write_text("# edited\n", encoding="utf-8")
        errors, _ = self.synchronize(check_only=True)
        self.assertTrue(errors)
        after = tree_snapshot(self.package)
        after["CHANGELOG.md"] = before["CHANGELOG.md"]
        self.assertEqual(after, before)


# --- the mission-control transform shapes --------------------------------------


# The module-scope split shape `executor_profile_lint.py` carries at the
# mission-control pin: the shim import at module scope, the load call inside a
# function far away. Reproduced verbatim in the parts the
# `resolve-bundled-fleet-module-split` rule is defined over, so a rule change
# that stops matching the pin shape fails here against the shape itself.
SPLIT_SHAPE_SOURCE = (
    "import sys\n"
    "from pathlib import Path\n"
    "\n"
    "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
    "\n"
    "import fleet_commons_shim  # noqa: E402  (after the sys.path shim, by design)\n"
    "\n"
    "\n"
    "def lint_body(body: str) -> tuple[int, list[str]]:\n"
    '    palette = fleet_commons_shim.load("tier_palette")\n'
    "    return 0, [str(palette)]\n"
)

# The function-scope guarded-contiguous shape `sdlc_manager.py` carries at the
# pin inside `_load_intent_envelope`: binding, guard, guarded insert, import,
# blank line, and the returned load, one contiguous block.
GUARDED_SHAPE_SOURCE = (
    "import sys\n"
    "from pathlib import Path\n"
    "\n"
    "\n"
    "def _load_intent_envelope():\n"
    '    """Lazy loader."""\n'
    "    scripts_dir = str(Path(__file__).resolve().parent)\n"
    "    if scripts_dir not in sys.path:\n"
    "        sys.path.insert(0, scripts_dir)\n"
    "    import fleet_commons_shim  # noqa: PLC0415\n"
    "\n"
    '    return fleet_commons_shim.load("intent_envelope")\n'
)

# The frontmatter shape all seven mission-control skills carry at the pin:
# name, a block-scalar description, a block-scalar when_to_use with blank
# lines inside it, then the body.
FRONTMATTER_SHAPE_SOURCE = (
    "---\n"
    "name: example\n"
    "description: |\n"
    "  A fixture skill.\n"
    "when_to_use: |\n"
    "  Use this fixture when:\n"
    "\n"
    "  - testing the fold\n"
    "---\n"
    "\n"
    "# Example skill\n"
)

#: The `resolve-package-root-marker` shapes, as in-test fixtures. The three
#: declared paths each carry a different subset of the four site classes, so
#: every fixture below mirrors one of them exactly (R42). The finder block's
#: two marker sites — the walk and the error text — are one match unit, not
#: two.
PACKAGE_ROOT_FINDER_SHAPE = (
    "def _find_package_root(start: Path | None = None) -> Path:\n"
    "    current = start or Path(__file__)\n"
    "    for parent in current.resolve().parents:\n"
    '        if (parent / ".claude-plugin" / "plugin.json").is_file():\n'
    "            return parent\n"
    "    raise RuntimeError(\n"
    '        f"package root containing .claude-plugin/plugin.json not found from '
    '{current.resolve()}"\n'
    "    )\n"
)

PACKAGE_ROOT_CALL_SHAPE = "PACKAGE_ROOT = _find_package_root()\n"

PACKAGE_ROOT_ISFILE_SHAPE = (
    '    assert (root / ".claude-plugin" / "plugin.json").is_file()\n'
)

PACKAGE_ROOT_RAISES_SHAPE = (
    '        RuntimeError, match=r"package root containing '
    '\\.claude-plugin/plugin\\.json not found"\n'
)

PACKAGE_ROOT_SCRIPT_SOURCE = (
    "from pathlib import Path\n"
    "\n"
    "\n"
    + PACKAGE_ROOT_FINDER_SHAPE
    + "\n"
    + PACKAGE_ROOT_CALL_SHAPE
)

PACKAGE_ROOT_PARITY_SOURCE = (
    "from pathlib import Path\n"
    "\n"
    "\n"
    + PACKAGE_ROOT_FINDER_SHAPE
    + "\n"
    + PACKAGE_ROOT_CALL_SHAPE
    + "\n"
    "def test_find_package_root_resolves_plugin_root() -> None:\n"
    "    root = _find_package_root()\n"
    + PACKAGE_ROOT_ISFILE_SHAPE
    + "\n"
    "def test_find_package_root_fails_loudly_when_missing(tmp_path: Path) -> None:\n"
    "    with pytest.raises(\n"
    + PACKAGE_ROOT_RAISES_SHAPE
    + "    ):\n"
    "        _find_package_root(Path('.'))\n"
)

PACKAGE_ROOT_TEMPLATE_SYNC_SOURCE = (
    "from pathlib import Path\n"
    "import sync_template_docs\n"
    "\n"
    "\n"
    "def test_find_package_root_resolves_plugin_root() -> None:\n"
    "    root = sync_template_docs._find_package_root()\n"
    + PACKAGE_ROOT_ISFILE_SHAPE
    + "\n"
    "def test_find_package_root_fails_loudly_when_missing(tmp_path: Path) -> None:\n"
    "    with pytest.raises(\n"
    + PACKAGE_ROOT_RAISES_SHAPE
    + "    ):\n"
    "        sync_template_docs._find_package_root(Path('.'))\n"
)


class SplitModuleRuleTests(unittest.TestCase):
    """`resolve-bundled-fleet-module-split`: one import block, one load call."""

    def transform(self, body: str) -> str:
        return svs.split_module_transform(body.encode("utf-8"), "scripts/example.py").decode(
            "utf-8"
        )

    def test_the_split_shape_is_rewritten_to_the_bundle(self) -> None:
        rewritten = self.transform(SPLIT_SHAPE_SOURCE)
        self.assertNotRegex(rewritten, SHIM_USE)
        self.assertIn(
            'sys.path.insert(0, str(Path(__file__).resolve().parent / "_bundled"))', rewritten
        )
        self.assertIn(
            "import tier_palette  # noqa: E402  (after the sys.path shim, by design)", rewritten
        )
        self.assertIn("    palette = tier_palette", rewritten)
        # Nothing outside the two matched sites moves.
        self.assertIn("def lint_body(body: str) -> tuple[int, list[str]]:", rewritten)

    def test_zero_matches_of_either_site_are_refused(self) -> None:
        with self.assertRaises(svs.SyncError) as no_block:
            self.transform("palette = 1\n")
        self.assertIn("found 0", str(no_block.exception))
        without_call = SPLIT_SHAPE_SOURCE.replace(
            'palette = fleet_commons_shim.load("tier_palette")', "palette = None"
        )
        with self.assertRaises(svs.SyncError) as no_call:
            self.transform(without_call)
        message = str(no_call.exception)
        self.assertIn("load(NAME) call site", message)
        self.assertIn("found 0", message)

    def test_multiple_matches_are_refused_never_first_match(self) -> None:
        doubled_block = SPLIT_SHAPE_SOURCE + "\n" + (
            "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
            "\n"
            "import fleet_commons_shim\n"
        )
        with self.assertRaises(svs.SyncError) as two_blocks:
            self.transform(doubled_block)
        message = str(two_blocks.exception)
        self.assertIn("import block", message)
        self.assertIn("found 2", message)
        doubled_call = SPLIT_SHAPE_SOURCE + (
            '\nother = fleet_commons_shim.load("tier_palette")\n'
        )
        with self.assertRaises(svs.SyncError) as two_calls:
            self.transform(doubled_call)
        self.assertIn("found 2", str(two_calls.exception))

    def test_the_contiguous_v1_shape_does_not_match_the_split_rule(self) -> None:
        """The frozen rule and the split rule describe disjoint shapes."""
        with self.assertRaises(svs.SyncError):
            self.transform(FIXTURE_SHIM_BLOCK + "NETWORK = 1\n")


class GuardedModuleRuleTests(unittest.TestCase):
    """`resolve-bundled-fleet-module-guarded`: one if-guarded contiguous block."""

    def transform(self, body: str) -> str:
        return svs.guarded_module_transform(body.encode("utf-8"), "scripts/example.py").decode(
            "utf-8"
        )

    def test_the_guarded_shape_is_rewritten_to_the_bundle(self) -> None:
        rewritten = self.transform(GUARDED_SHAPE_SOURCE)
        self.assertNotRegex(rewritten, SHIM_USE)
        self.assertIn(
            '    scripts_dir = str(Path(__file__).resolve().parent / "_bundled")', rewritten
        )
        self.assertIn("    if scripts_dir not in sys.path:", rewritten)
        self.assertIn("        sys.path.insert(0, scripts_dir)", rewritten)
        self.assertIn("    import intent_envelope  # noqa: PLC0415", rewritten)
        self.assertIn("    return intent_envelope", rewritten)
        # The lazy, function-scope import survives: no module-scope import appeared.
        self.assertIsNone(re.search(r"^import intent_envelope", rewritten, re.MULTILINE))

    def test_zero_matches_are_refused(self) -> None:
        with self.assertRaises(svs.SyncError) as caught:
            self.transform("def _load():\n    return None\n")
        self.assertIn("found 0", str(caught.exception))

    def test_multiple_matches_are_refused_never_first_match(self) -> None:
        second_body = GUARDED_SHAPE_SOURCE.split("def _load_intent_envelope():\n", 1)[1]
        doubled = GUARDED_SHAPE_SOURCE + "\n\n" + "def second():\n" + second_body
        with self.assertRaises(svs.SyncError) as caught:
            self.transform(doubled)
        self.assertIn("found 2", str(caught.exception))

    def test_a_block_whose_lines_disagree_on_the_binding_is_refused(self) -> None:
        mismatched = GUARDED_SHAPE_SOURCE.replace(
            "    if scripts_dir not in sys.path:", "    if other_dir not in sys.path:"
        )
        with self.assertRaises(svs.SyncError):
            self.transform(mismatched)


class FrontmatterRuleTests(unittest.TestCase):
    """`normalize-skill-frontmatter`: fold when_to_use under metadata."""

    def transform(self, body: str) -> str:
        return svs.normalize_skill_frontmatter(
            body.encode("utf-8"), "skills/example/SKILL.md"
        ).decode("utf-8")

    def test_the_key_is_folded_under_metadata_with_its_value_reindented(self) -> None:
        rewritten = self.transform(FRONTMATTER_SHAPE_SOURCE)
        expected = (
            "---\n"
            "name: example\n"
            "description: |\n"
            "  A fixture skill.\n"
            "metadata:\n"
            "  when_to_use: |\n"
            "    Use this fixture when:\n"
            "\n"
            "    - testing the fold\n"
            "---\n"
            "\n"
            "# Example skill\n"
        )
        self.assertEqual(rewritten, expected)
        fields = check_repo.read_frontmatter(rewritten)
        self.assertIsNotNone(fields)
        assert fields is not None
        self.assertEqual(sorted(fields), ["description", "metadata", "name"])
        for field in fields:
            self.assertIn(field, check_repo.SKILL_FRONTMATTER_FIELDS)
        # The body below the frontmatter is untouched.
        self.assertTrue(rewritten.endswith("# Example skill\n"))

    def test_the_fold_is_deterministic_and_idempotent(self) -> None:
        once = svs.normalize_skill_frontmatter(
            FRONTMATTER_SHAPE_SOURCE.encode("utf-8"), "skills/example/SKILL.md"
        )
        again = svs.normalize_skill_frontmatter(once, "skills/example/SKILL.md")
        self.assertEqual(once, again, "a second application is a no-op")
        self.assertEqual(
            once,
            svs.normalize_skill_frontmatter(
                FRONTMATTER_SHAPE_SOURCE.encode("utf-8"), "skills/example/SKILL.md"
            ),
            "the same input always produces the same output",
        )

    def test_a_frontmatter_without_the_key_is_returned_unchanged(self) -> None:
        payload = ("---\nname: example\ndescription: fixture\n---\n# body\n").encode("utf-8")
        self.assertEqual(svs.normalize_skill_frontmatter(payload, "skills/x/SKILL.md"), payload)

    def test_an_unterminated_frontmatter_is_refused(self) -> None:
        with self.assertRaises(svs.SyncError) as caught:
            self.transform("---\nname: example\nwhen_to_use: |\n  use it\n")
        self.assertIn("no closing ---", str(caught.exception))

    def test_a_document_without_frontmatter_is_refused(self) -> None:
        with self.assertRaises(svs.SyncError):
            self.transform("# not frontmatter\n")

    def test_two_when_to_use_keys_are_refused(self) -> None:
        doubled = FRONTMATTER_SHAPE_SOURCE.replace(
            "---\n\n# Example skill\n", "when_to_use: again\n---\n\n# Example skill\n"
        )
        with self.assertRaises(svs.SyncError) as caught:
            self.transform(doubled)
        self.assertIn("found 2", str(caught.exception))

    def test_an_existing_metadata_key_beside_the_fold_is_refused(self) -> None:
        """Folding under an existing mapping is a shape version 1 does not describe."""
        with_metadata = FRONTMATTER_SHAPE_SOURCE.replace(
            "when_to_use: |", "metadata:\n  owner: fixture\nwhen_to_use: |"
        )
        with self.assertRaises(svs.SyncError) as caught:
            self.transform(with_metadata)
        self.assertIn("metadata", str(caught.exception))


#: A synthetic upstream shaped like mission-control's Lane A: the two shim
#: shapes, the frontmatter shape, and the dropped shim itself.
class PackageRootMarkerRuleTests(unittest.TestCase):
    """`resolve-package-root-marker` v2: per-file site counts, exactly-one
    discipline, idempotence, and every refusal branch (R42).

    The three declared paths carry different site subsets, so each fixture
    mirrors one of them: the script carries the finder and its module-scope
    call; the parity test adds the `.is_file()` assertion and the
    `pytest.raises` error-text match; the template-sync test carries only the
    two assertion sites, because its subject is the already-transformed
    module.
    """

    def transform(self, body: str, target: str) -> str:
        return svs.package_root_marker_transform(body.encode("utf-8"), target).decode(
            "utf-8"
        )

    def assert_refused(self, body: str, target: str, needle: str, label: str) -> None:
        with self.assertRaises(svs.SyncError) as caught:
            self.transform(body, target)
        self.assertIn(needle, str(caught.exception), label)

    def test_the_script_shape_is_rewritten_both_marker_sites(self) -> None:
        rewritten = self.transform(PACKAGE_ROOT_SCRIPT_SOURCE, "scripts/sync_template_docs.py")
        self.assertNotIn(".claude-plugin", rewritten)
        self.assertIn('if (parent / "com.infiquetra.claude" / "plugin.json").is_file()', rewritten)
        self.assertIn("package root containing com.infiquetra.claude/plugin.json not found from", rewritten)
        self.assertIn("PACKAGE_ROOT = _find_package_root()", rewritten)

    def test_the_parity_shape_rewrites_all_four_site_classes(self) -> None:
        rewritten = self.transform(PACKAGE_ROOT_PARITY_SOURCE, "tests/test_issue_contract_parity.py")
        self.assertNotIn(".claude-plugin", rewritten)
        self.assertIn('assert (root / "com.infiquetra.claude" / "plugin.json").is_file()', rewritten)
        self.assertIn(r'com\.infiquetra\.claude/plugin\.json not found', rewritten)
        self.assertIn('(parent / "com.infiquetra.claude" / "plugin.json").is_file()', rewritten)

    def test_the_template_sync_shape_rewrites_only_the_assertion_sites(self) -> None:
        rewritten = self.transform(PACKAGE_ROOT_TEMPLATE_SYNC_SOURCE, "tests/test_template_sync.py")
        self.assertNotIn(".claude-plugin", rewritten)
        self.assertNotIn("def _find_package_root", rewritten)
        self.assertIn('assert (root / "com.infiquetra.claude" / "plugin.json").is_file()', rewritten)
        self.assertIn(r'com\.infiquetra\.claude/plugin\.json not found', rewritten)

    def test_a_second_application_is_a_no_op_on_every_shape(self) -> None:
        for body, target in (
            (PACKAGE_ROOT_SCRIPT_SOURCE, "scripts/sync_template_docs.py"),
            (PACKAGE_ROOT_PARITY_SOURCE, "tests/test_issue_contract_parity.py"),
            (PACKAGE_ROOT_TEMPLATE_SYNC_SOURCE, "tests/test_template_sync.py"),
        ):
            with self.subTest(target=target):
                once = svs.package_root_marker_transform(body.encode("utf-8"), target)
                again = svs.package_root_marker_transform(once, target)
                self.assertEqual(once, again, "a second application is not a no-op")

    def test_the_transform_is_reproducible_from_the_source_bytes_alone(self) -> None:
        for body, target in (
            (PACKAGE_ROOT_SCRIPT_SOURCE, "scripts/sync_template_docs.py"),
            (PACKAGE_ROOT_PARITY_SOURCE, "tests/test_issue_contract_parity.py"),
        ):
            with self.subTest(target=target):
                first = svs.package_root_marker_transform(body.encode("utf-8"), target)
                second = svs.package_root_marker_transform(body.encode("utf-8"), target)
                self.assertEqual(first, second)

    def test_an_unknown_path_is_refused(self) -> None:
        self.assert_refused(
            PACKAGE_ROOT_PARITY_SOURCE, "tests/test_some_other.py",
            "no unique site-count row", "unknown path",
        )

    def test_a_site_count_mismatch_is_refused_naming_the_class(self) -> None:
        doubled = PACKAGE_ROOT_PARITY_SOURCE.replace(
            PACKAGE_ROOT_ISFILE_SHAPE,
            PACKAGE_ROOT_ISFILE_SHAPE + "\n" + PACKAGE_ROOT_ISFILE_SHAPE,
        )
        self.assert_refused(
            doubled, "tests/test_issue_contract_parity.py", "is_file site(s)", "count mismatch",
        )

    def test_a_zero_match_body_is_refused(self) -> None:
        self.assert_refused(
            "def unrelated():\n    return 1\n", "scripts/sync_template_docs.py",
            "found 0", "zero matches",
        )

    def test_duplicated_finder_definitions_are_refused(self) -> None:
        doubled = (
            PACKAGE_ROOT_SCRIPT_SOURCE
            + "\n"
            + PACKAGE_ROOT_FINDER_SHAPE
        )
        self.assert_refused(
            doubled, "scripts/sync_template_docs.py", "found 2", "duplicated finder",
        )

    def test_duplicated_module_scope_calls_are_refused(self) -> None:
        doubled = PACKAGE_ROOT_SCRIPT_SOURCE + "\n" + PACKAGE_ROOT_CALL_SHAPE
        self.assert_refused(
            doubled, "scripts/sync_template_docs.py", "call site(s)", "duplicated call",
        )

    def test_disagreeing_finder_marker_sites_are_refused(self) -> None:
        disagreeing = PACKAGE_ROOT_SCRIPT_SOURCE.replace(
            'f"package root containing .claude-plugin/plugin.json not found from ',
            'f"package root containing com.infiquetra.claude/plugin.json not found from ',
        )
        self.assert_refused(
            disagreeing, "scripts/sync_template_docs.py", "disagree", "disagreeing markers",
        )

    def test_a_call_before_the_definition_is_refused(self) -> None:
        reordered = (
            "from pathlib import Path\n\n\n" + PACKAGE_ROOT_CALL_SHAPE + "\n" + PACKAGE_ROOT_FINDER_SHAPE
        )
        self.assert_refused(
            reordered, "scripts/sync_template_docs.py",
            "before a _find_package_root definition", "call before definition",
        )

    def test_an_unrecognized_marker_is_refused_by_name(self) -> None:
        third = PACKAGE_ROOT_TEMPLATE_SYNC_SOURCE.replace(".claude-plugin", "third.party.dir")
        self.assert_refused(
            third, "tests/test_template_sync.py", "does not describe", "third marker",
        )

    def test_an_unknown_marker_at_the_raises_site_is_refused_by_name(self) -> None:
        unknown = PACKAGE_ROOT_TEMPLATE_SYNC_SOURCE.replace(
            r'\.claude-plugin/plugin\.json not found"',
            r'\.third.marker/plugin\.json not found"',
        )
        self.assert_refused(
            unknown, "tests/test_template_sync.py", "does not describe", "raises marker",
        )

    def test_mixed_upstream_and_portable_sites_are_refused(self) -> None:
        mixed = PACKAGE_ROOT_PARITY_SOURCE.replace(
            PACKAGE_ROOT_ISFILE_SHAPE,
            '    assert (root / "com.infiquetra.claude" / "plugin.json").is_file()\n',
        )
        self.assert_refused(mixed, "tests/test_issue_contract_parity.py", "mix", "mixed markers")

    def test_a_half_transformed_file_is_refused_not_shipped(self) -> None:
        """F21: a marker occurrence outside the declared site shapes must never
        survive the transform, on either the rewrite path or the no-op path."""
        literal = PACKAGE_ROOT_TEMPLATE_SYNC_SOURCE + (
            '\nMARKER_NOTE = ".claude-plugin/plugin.json"  # outside every site shape\n'
        )
        self.assert_refused(
            literal, "tests/test_template_sync.py",
            "outside the declared site shapes", "residual marker",
        )
        portable_plus_literal = self.transform(
            PACKAGE_ROOT_TEMPLATE_SYNC_SOURCE, "tests/test_template_sync.py"
        ) + '\nMARKER_NOTE = ".claude-plugin/plugin.json"\n'
        self.assert_refused(
            portable_plus_literal, "tests/test_template_sync.py",
            "outside the declared site shapes", "residual on no-op path",
        )

    def test_an_incomplete_site_count_row_is_refused(self) -> None:
        original = svs.PACKAGE_ROOT_MARKER_SITE_COUNTS
        broken = {
            package: dict(slice_rows)
            for package, slice_rows in original.items()
        }
        broken["mission-control"]["tests/test_template_sync.py"] = {"finder": 0, "call": 0}
        svs.PACKAGE_ROOT_MARKER_SITE_COUNTS = broken
        try:
            self.assert_refused(
                PACKAGE_ROOT_TEMPLATE_SYNC_SOURCE, "tests/test_template_sync.py",
                "incomplete", "incomplete row",
            )
        finally:
            svs.PACKAGE_ROOT_MARKER_SITE_COUNTS = original

    def test_the_declared_table_rows_all_state_four_site_classes(self) -> None:
        for package, slice_rows in svs.PACKAGE_ROOT_MARKER_SITE_COUNTS.items():
            for path, row in slice_rows.items():
                with self.subTest(package=package, path=path):
                    self.assertEqual(
                        set(row), {"finder", "call", "is_file", "raises"},
                        f"{path} declares an incomplete site-count row",
                    )

    def test_the_rule_string_names_every_table_path_and_count(self) -> None:
        """F41/F75: the recorded rule prose must not contradict the table that
        produced the bytes, on paths AND on counts. Rendering the prose from
        the table would change the recorded transform_rule bytes (and
        therefore the regenerated provenance), so the join is asserted here:
        every table path appears in the rule string, and each path's clause
        names exactly the site classes its row declares."""
        rule = svs.PACKAGE_ROOT_MARKER_TRANSFORM_RULE
        for package, slice_rows in svs.PACKAGE_ROOT_MARKER_SITE_COUNTS.items():
            for path, row in slice_rows.items():
                with self.subTest(package=package, path=path):
                    self.assertIn(
                        path,
                        rule,
                        f"the rule string does not describe {path}, whose site counts the "
                        "table declares",
                    )
                    # Slice the clause from this path's name to the next path's
                    # name — or, for the last path, to the end of its own
                    # sentence — so the shared preamble and the trailing rule
                    # prose cannot satisfy a count.
                    positions = sorted(
                        rule.index(p)
                        for slice_paths in svs.PACKAGE_ROOT_MARKER_SITE_COUNTS.values()
                        for p in slice_paths
                        if p in rule
                    )
                    own = rule.index(path)
                    following = [pos for pos in positions if pos > own]
                    if following:
                        clause = rule[own : min(following)]
                    else:
                        sentence_end = rule[own:].index(". ") + 1
                        clause = rule[own : own + sentence_end]
                    for site_class in svs.SITE_CLASSES:
                        keyword = {
                            "finder": "definition",
                            "call": "call",
                            "is_file": "assert",
                            "raises": "match",
                        }[site_class]
                        self.assertEqual(
                            clause.count(keyword),
                            row[site_class],
                            f"{path}: the prose states the {site_class} count as "
                            f"{clause.count(keyword)} occurrences, the table declares "
                            f"{row[site_class]}",
                        )


class PlanSyncPreconditionTests(SyncFixture):
    """F60: the descriptor-level refusal dispatches through plan_sync, not
    just the unit: a descriptor that selects the marker rule with a
    client_extension_dir that does not name the marker directory refuses at
    plan time, naming both values."""

    def setUp(self) -> None:
        super().setUp()
        base = Path(self._temporary.name) / "upstream-precondition"
        files = dict(MISSION_SHAPED_SOURCE)
        files["scripts/sync_template_docs.py"] = PACKAGE_ROOT_SCRIPT_SOURCE
        self.source = base
        self.commit = make_source_checkout(base, files)

    def _marker_config(self, client_extension_dir: str) -> port_config.PortConfig:
        return port_config.parse(
            {
                "schema_version": port_config.SCHEMA_VERSION,
                "package": CONFIG.name,
                "package_root": CONFIG.package_root,
                "package_manifest": CONFIG.package_manifest,
                "source": {
                    "repository": CONFIG.source.repository,
                    "package_path": CONFIG.source.package_path,
                    "manifest_path": ".claude-plugin/plugin.json",
                    "client_extension_dir": client_extension_dir,
                },
                "custody": {
                    "byte_copies": ["CHANGELOG.md"],
                    "entrypoint_transforms": [
                        {"path": "scripts/split_client.py", "rule": svs.SPLIT_BUNDLED_TRANSFORM_NAME},
                        {"path": "scripts/guarded_client.py", "rule": svs.GUARDED_BUNDLED_TRANSFORM_NAME},
                        {"path": "skills/example/SKILL.md", "rule": svs.FRONTMATTER_TRANSFORM_NAME},
                        {"path": "scripts/sync_template_docs.py", "rule": svs.PACKAGE_ROOT_MARKER_TRANSFORM_NAME},
                    ],
                    "dropped_from_source": ["scripts/fleet_commons_shim.py"],
                },
                "assessment": {
                    "credential_prefixes": list(CONFIG.assessment.credential_prefixes),
                    "package_scripts": list(CONFIG.assessment.package_scripts),
                    "mutating_operations": sorted(CONFIG.assessment.mutating_operations),
                    "entrypoints": list(CONFIG.assessment.entrypoints),
                    "skill_units": list(CONFIG.assessment.skill_units),
                    "declared_none": list(CONFIG.assessment.declared_none),
                },
                "provenance": {
                    "notes": [],
                    "dropped_reason": "Replaced by the build-time Fleet Core bundle.",
                },
            },
            root=CONFIG.root,
            path=CONFIG.path,
        )

    def test_plan_sync_refuses_a_mismatched_client_extension_dir(self) -> None:
        config = self._marker_config("com.example.client")
        with self.assertRaises(svs.SyncError) as caught:
            svs.plan_sync(config, self.source, self.commit)
        message = str(caught.exception)
        self.assertIn("com.example.client", message)
        self.assertIn(svs.PORTABLE_PACKAGE_ROOT_MARKER, message)

    def test_plan_sync_accepts_the_matching_extension_dir(self) -> None:
        config = self._marker_config("com.infiquetra.claude")
        planned = svs.plan_sync(config, self.source, self.commit)
        self.assertTrue(planned)


MISSION_SHAPED_SOURCE: dict[str, str] = {
    ".claude-plugin/plugin.json": FIXTURE_MANIFEST,
    "CHANGELOG.md": "# fixture changelog\n",
    "scripts/split_client.py": SPLIT_SHAPE_SOURCE,
    "scripts/guarded_client.py": GUARDED_SHAPE_SOURCE,
    "skills/example/SKILL.md": FRONTMATTER_SHAPE_SOURCE,
    "scripts/fleet_commons_shim.py": "SHIM = 1\n",
}


def mission_shaped_config(**entrypoint_overrides: object) -> port_config.PortConfig:
    """A schema-3 descriptor for the mission-shaped fixture, built like the committed ones."""
    entrypoints = [
        {"path": "scripts/split_client.py", "rule": svs.SPLIT_BUNDLED_TRANSFORM_NAME},
        {"path": "scripts/guarded_client.py", "rule": svs.GUARDED_BUNDLED_TRANSFORM_NAME},
        {"path": "skills/example/SKILL.md", "rule": svs.FRONTMATTER_TRANSFORM_NAME},
    ]
    entrypoints = [dict(entry, **entrypoint_overrides) for entry in entrypoints]
    return port_config.parse(
        {
            "schema_version": port_config.SCHEMA_VERSION,
            "package": CONFIG.name,
            "package_root": CONFIG.package_root,
            "package_manifest": CONFIG.package_manifest,
            "source": {
                "repository": CONFIG.source.repository,
                "package_path": CONFIG.source.package_path,
                "manifest_path": ".claude-plugin/plugin.json",
                "client_extension_dir": "com.infiquetra.claude",
            },
            "custody": {
                "byte_copies": ["CHANGELOG.md"],
                "entrypoint_transforms": entrypoints,
                "dropped_from_source": ["scripts/fleet_commons_shim.py"],
            },
            "assessment": {
                "credential_prefixes": list(CONFIG.assessment.credential_prefixes),
                "package_scripts": list(CONFIG.assessment.package_scripts),
                "mutating_operations": sorted(CONFIG.assessment.mutating_operations),
                "entrypoints": list(CONFIG.assessment.entrypoints),
                "skill_units": list(CONFIG.assessment.skill_units),
                "declared_none": list(CONFIG.assessment.declared_none),
            },
            "provenance": {
                "notes": [],
                "dropped_reason": "Replaced by the build-time Fleet Core bundle.",
            },
        },
        root=CONFIG.root,
        path=CONFIG.path,
    )


class MissionShapedSyncTests(SyncFixture):
    """The new rules end-to-end: sync the mission-shaped fixture and read the manifest."""

    def setUp(self) -> None:
        super().setUp()
        base = Path(self._temporary.name) / "upstream-mission-shaped"
        self.commit = make_source_checkout(base, MISSION_SHAPED_SOURCE)
        self.source = base
        self.config = mission_shaped_config()

    def synchronize_shaped(self, **keywords: object) -> tuple[list[str], str]:
        return svs.synchronize(self.config, self.source, self.commit, root=self.target, **keywords)

    def test_each_rule_is_recorded_with_its_name_version_and_digests(self) -> None:
        self.synchronize_shaped()
        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        transforms = {
            entry["path"]: entry
            for entry in manifest["files"]
            if entry["classification"] == check_repo.TRANSFORM
        }
        expected_rules = {
            "scripts/split_client.py": (
                svs.SPLIT_BUNDLED_TRANSFORM_NAME,
                svs.SPLIT_BUNDLED_TRANSFORM_VERSION,
            ),
            "scripts/guarded_client.py": (
                svs.GUARDED_BUNDLED_TRANSFORM_NAME,
                svs.GUARDED_BUNDLED_TRANSFORM_VERSION,
            ),
            "skills/example/SKILL.md": (
                svs.FRONTMATTER_TRANSFORM_NAME,
                svs.FRONTMATTER_TRANSFORM_VERSION,
            ),
            # The client manifest is the one transform no descriptor entry
            # selects: it always relocates under its own rule.
            f"{CONFIG.source.client_extension_dir}/plugin.json": (
                svs.MANIFEST_TRANSFORM_NAME,
                svs.MANIFEST_TRANSFORM_VERSION,
            ),
        }
        self.assertEqual(sorted(transforms), sorted(expected_rules))
        rewrites = set(expected_rules) - {f"{CONFIG.source.client_extension_dir}/plugin.json"}
        for path, (name, version) in expected_rules.items():
            with self.subTest(path=path):
                entry = transforms[path]
                self.assertEqual(entry["transform"], name)
                self.assertEqual(entry["transform_version"], version)
                for field in ("source_sha256", "sha256"):
                    self.assertRegex(entry[field], r"^[0-9a-f]{64}$")
                if path in rewrites:
                    # The manifest relocation preserves bytes and derives only
                    # the output path; every rewriting rule must change some.
                    self.assertNotEqual(
                        entry["source_sha256"],
                        entry["sha256"],
                        "the rewrite changed no byte, so the output still carries "
                        "the shim shape",
                    )
                self.assertTrue(entry["transform_rule"].strip())

    def test_the_transformed_outputs_carry_no_shim_import(self) -> None:
        self.synchronize_shaped()
        for relative in ("scripts/split_client.py", "scripts/guarded_client.py"):
            with self.subTest(client=relative):
                body = (self.package / relative).read_text(encoding="utf-8")
                self.assertIsNone(SHIM_USE.search(body))
        self.assertEqual(check_repo.check_provenance_manifests(self.target), [])

    def test_resync_is_a_noop_and_check_mode_agrees(self) -> None:
        self.synchronize_shaped()
        before = tree_snapshot(self.package)
        written, _ = self.synchronize_shaped()
        self.assertEqual(written, [])
        self.assertEqual(tree_snapshot(self.package), before)
        errors, _ = self.synchronize_shaped(check_only=True)
        self.assertEqual(errors, [])

    def test_a_rule_name_the_tool_does_not_implement_is_refused(self) -> None:
        self.config = mission_shaped_config(rule="resolve-bundled-fleet-module-nonexistent")
        with self.assertRaises(svs.SyncError) as caught:
            self.synchronize_shaped()
        message = str(caught.exception)
        self.assertIn("does not implement", message)
        self.assertIn("resolve-bundled-fleet-module-nonexistent", message)

    def test_a_path_with_no_rule_named_is_refused(self) -> None:
        with self.assertRaises(svs.SyncError) as caught:
            svs.resolve_transform_rule(self.config, "scripts/unlisted.py")
        self.assertIn("names no transform rule", str(caught.exception))

    def test_rule_names_register_exactly_once(self) -> None:
        rule = svs.BUNDLED_MODULE_RULE
        with self.assertRaises(ValueError) as caught:
            svs._build_rule_registry(rule, rule)
        self.assertIn("registered twice", str(caught.exception))
        expected = {
            svs.MANIFEST_TRANSFORM_NAME,
            svs.BUNDLED_TRANSFORM_NAME,
            svs.SPLIT_BUNDLED_TRANSFORM_NAME,
            svs.GUARDED_BUNDLED_TRANSFORM_NAME,
            svs.FRONTMATTER_TRANSFORM_NAME,
            svs.PACKAGE_ROOT_MARKER_TRANSFORM_NAME,
            svs.PIN_NPX_TRANSFORM_NAME,
            svs.AGENT_SKILL_FRONTMATTER_TRANSFORM_NAME,
            svs.TRIM_SKILL_TRANSFORM_NAME,
            svs.VENDOR_SKILL_TRANSFORM_NAME,
        }
        self.assertEqual(set(svs.TRANSFORM_RULES), expected)
        # Only the four third-party skill rules read the descriptor; every rule
        # that predates them is still called with its two positional arguments.
        self.assertEqual(
            {name for name, rule in svs.TRANSFORM_RULES.items() if rule.contextual},
            {
                svs.PIN_NPX_TRANSFORM_NAME,
                svs.AGENT_SKILL_FRONTMATTER_TRANSFORM_NAME,
                svs.TRIM_SKILL_TRANSFORM_NAME,
                svs.VENDOR_SKILL_TRANSFORM_NAME,
            },
        )


# --- target-owned portable source ---------------------------------------------


class TargetOwnedTests(SyncFixture):
    def test_target_owned_files_are_never_overwritten_or_removed(self) -> None:
        owned = {
            "plugin.json": '{"name": "unifi"}\n',
            "fleet-bundle.json": '{"schema_version": "1"}\n',
            "scripts/site_profile.py": "PROFILE = 1\n",
            "scripts/discover.py": "DISCOVER = 1\n",
            "references/site-profile.md": "# profile reference\n",
            "skills/unifi-network/scripts/_bundled/retry_backoff.py": "BUNDLED = 1\n",
        }
        for relative, body in owned.items():
            write(self.package / relative, body)
        before = {relative: check_repo.sha256_text(body) for relative, body in owned.items()}

        self.synchronize()

        for relative, digest in before.items():
            target = self.package / relative
            self.assertTrue(target.is_file(), f"synchronization removed target-owned {relative}")
            self.assertEqual(
                check_repo.sha256_path(target), digest, f"synchronization overwrote {relative}"
            )

        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        recorded = {
            entry["path"]
            for entry in manifest["files"]
            if entry["classification"] == check_repo.TARGET_OWNED
        }
        self.assertEqual(recorded, set(owned))

    def test_a_synchronization_leaves_the_portable_readme_untouched(self) -> None:
        """The portable README is target-owned, so a resync must not restore upstream bytes.

        `plugins/unifi/README.md` documents this package; the upstream README
        documents the Claude Code plugin. While `README.md` sat in
        `PORTABLE_BYTE_COPIES` the next `synchronize()` would have copied the
        upstream text over the portable file, contradicting both the manifest
        classification and the recorded custody decision.
        """
        portable = write(self.package / "README.md", PORTABLE_README)
        self.assertNotEqual(
            PORTABLE_README,
            FIXTURE_SOURCE["README.md"],
            "the fixture cannot detect an overwrite it would not change",
        )

        written, _ = self.synchronize()

        self.assertNotIn("README.md", written, "synchronization wrote a target-owned path")
        self.assertEqual(
            portable.read_text(encoding="utf-8"),
            PORTABLE_README,
            "synchronization overwrote the portable README with upstream bytes",
        )

        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        entry = next(item for item in manifest["files"] if item["path"] == "README.md")
        self.assertEqual(entry["classification"], check_repo.TARGET_OWNED)
        self.assertNotIn("sha256", entry)
        self.assertNotIn("source_path", entry)

        errors, _ = self.synchronize(check_only=True)
        self.assertEqual(errors, [], "check mode disagrees with the tree the write path produced")

    def test_a_manifest_from_before_the_custody_change_does_not_delete_the_readme(self) -> None:
        """The hazard the custody change introduces, and the guard that closes it.

        A tree synchronized before `README.md` became target-owned still carries
        a manifest recording it as an upstream byte copy. Stale cleanup deletes
        every managed path the current plan no longer produces, so without the
        superseded set being subtracted from that stale set, the first run after
        the change unlinks the portable README instead of preserving it.
        """
        portable = write(self.package / "README.md", PORTABLE_README)
        self.synchronize()

        manifest_path = self.package / "PROVENANCE.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"] = [
            entry for entry in manifest["files"] if entry["path"] != "README.md"
        ]
        manifest["files"].append(
            {
                "path": "README.md",
                "classification": check_repo.BYTE_COPY,
                "source_path": f"{CONFIG.source.package_path}/README.md",
                "sha256": check_repo.sha256_text(FIXTURE_SOURCE["README.md"]),
            }
        )
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        self.synchronize()

        self.assertTrue(portable.is_file(), "stale cleanup deleted the portable README")
        self.assertEqual(portable.read_text(encoding="utf-8"), PORTABLE_README)

        errors, _ = self.synchronize(check_only=True)
        self.assertEqual(
            [error for error in errors if "README.md" in error],
            [],
            "check mode reports the target-owned README as a stale synchronized file",
        )

    def test_the_superseded_readme_is_classified_rather_than_dropped(self) -> None:
        """Removing a path from the byte-copy table must not make it unclassified.

        `classify_source_tree` refuses an upstream path no rule names, because a
        dropped path is how a derived tree quietly stops being a copy of
        anything. The superseded set is what keeps that refusal honest after the
        custody change.
        """
        self.assertNotIn("README.md", CONFIG.custody.byte_copies)
        self.assertIn("README.md", CONFIG.custody.superseded_by_target_owned)
        svs.classify_source_tree(CONFIG, sorted(FIXTURE_SOURCE))

        without_supersession = variant_config(
            superseded_by_target_owned=[
                name for name in CONFIG.custody.superseded_by_target_owned if name != "README.md"
            ]
        )
        with self.assertRaises(svs.SyncError) as caught:
            svs.classify_source_tree(without_supersession, sorted(FIXTURE_SOURCE))
        self.assertIn("no custody assignment", str(caught.exception))
        self.assertIn("plugins/unifi/README.md", str(caught.exception))

    def test_a_stale_synchronized_path_is_removed_but_target_owned_source_is_not(self) -> None:
        self.synchronize()
        orphan = self.package / "skills" / "unifi-network" / "scripts" / "retired_client.py"
        write(orphan, "RETIRED = 1\n")
        manifest_path = self.package / "PROVENANCE.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"].append(
            {
                "path": "skills/unifi-network/scripts/retired_client.py",
                "classification": check_repo.BYTE_COPY,
                "source_path": "plugins/unifi/skills/unifi-network/scripts/retired_client.py",
                "sha256": check_repo.sha256_text("RETIRED = 1\n"),
            }
        )
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        owned = write(self.package / "scripts" / "drift.py", "DRIFT = 1\n")

        self.synchronize()

        self.assertFalse(orphan.exists(), "a stale synchronized path survived")
        self.assertTrue(owned.is_file(), "target-owned source was removed")


# --- a hostile provenance manifest ---------------------------------------------


class ManifestPathSafetyTests(SyncFixture):
    """`PROVENANCE.json` is untrusted input, and stale cleanup unlinks what it names.

    A manifest arrives on disk from an earlier run, a merge, a patch, or an
    attacker with write access to the tree, and synchronization deletes every
    managed path it records that the current plan no longer produces. Without a
    containment check, `plugin_dir / "/etc/hosts"` is `/etc/hosts` and
    `../../..` climbs out, so the cleanup step deletes any user-writable file
    the manifest names. Each test below plants a victim file outside the package
    and proves that the victim survives, that synchronization refuses, and that
    nothing was written before the refusal.
    """

    def plant_victim(self, name: str) -> Path:
        """A file outside the package that no synchronization may ever touch."""
        return write(Path(self._temporary.name) / "outside" / name, "DO NOT DELETE\n")

    def record_managed_path(self, path_value: str) -> None:
        """Add one managed entry to the manifest on disk, as a hostile writer would."""
        manifest_path = self.package / "PROVENANCE.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"].append(
            {
                "path": path_value,
                "classification": check_repo.BYTE_COPY,
                "source_path": f"{CONFIG.source.package_path}/retired.py",
                "sha256": check_repo.sha256_text("DO NOT DELETE\n"),
            }
        )
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    def assert_refused(self, victim: Path) -> str:
        """Both commands refuse, the victim survives, and no byte was written first."""
        # A managed file removed from the tree is the write the run would make
        # first. It must still be missing afterwards: the refusal has to land
        # before any write, not part-way through one.
        rewritten = self.package / "CHANGELOG.md"
        rewritten.unlink()

        with self.assertRaises(svs.SyncError) as caught:
            self.synchronize()
        self.assertTrue(victim.is_file(), "synchronization deleted a file outside the package")
        self.assertFalse(rewritten.exists(), "the refusal landed after a write, not before one")

        with self.assertRaises(svs.SyncError):
            self.synchronize(check_only=True)
        self.assertTrue(victim.is_file(), "check mode deleted a file outside the package")
        return str(caught.exception)

    def test_an_absolute_managed_path_is_refused_and_deletes_nothing(self) -> None:
        self.synchronize()
        victim = self.plant_victim("absolute-victim.txt")
        self.record_managed_path(str(victim))
        message = self.assert_refused(victim)
        self.assertIn("unsafe managed path", message)
        self.assertIn(str(victim), message)

    def test_a_traversing_managed_path_is_refused_and_deletes_nothing(self) -> None:
        self.synchronize()
        victim = self.plant_victim("traversal-victim.txt")
        traversal = "../../../outside/traversal-victim.txt"
        self.assertEqual((self.package / traversal).resolve(), victim.resolve())
        self.record_managed_path(traversal)
        message = self.assert_refused(victim)
        self.assertIn("unsafe managed path", message)
        self.assertIn(traversal, message)

    def test_a_symlinked_managed_path_is_refused_and_deletes_nothing(self) -> None:
        """The escape a lexical check cannot see: no `..`, no leading slash, still outside."""
        self.synchronize()
        victim = self.plant_victim("symlink-victim.txt")
        link = self.package / "skills" / "escape"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(victim.parent, target_is_directory=True)
        escaping = "skills/escape/symlink-victim.txt"
        self.assertFalse(Path(escaping).is_absolute())
        self.assertNotIn("..", Path(escaping).parts)
        self.record_managed_path(escaping)
        message = self.assert_refused(victim)
        self.assertIn("resolves outside the package", message)
        self.assertIn(escaping, message)

    def test_the_package_directory_itself_is_not_a_managed_path(self) -> None:
        """`.` resolves to the package root, which is a directory no cleanup may name."""
        self.synchronize()
        with self.assertRaises(svs.SyncError) as caught:
            svs.resolve_managed_path(self.package, ".")
        self.assertIn("resolves outside the package", str(caught.exception))
        self.assertTrue(self.package.is_dir())

    def test_a_blank_managed_path_is_refused(self) -> None:
        for value in ("", "   ", None, 7):
            with self.subTest(value=value):
                with self.assertRaises(svs.SyncError):
                    svs.resolve_managed_path(self.package, value)  # type: ignore[arg-type]

    def test_an_ordinary_package_relative_path_still_resolves(self) -> None:
        """The guard refuses escapes without narrowing what synchronization may write."""
        self.assertEqual(
            svs.resolve_managed_path(self.package, "skills/unifi-network/SKILL.md"),
            self.package / "skills" / "unifi-network" / "SKILL.md",
        )


# --- the shipped package -------------------------------------------------------


def _skip_unless_shipped(test: unittest.TestCase) -> Path:
    package = ROOT / "plugins" / CONFIG.name
    if not (package / "PROVENANCE.json").is_file():
        test.skipTest(
            "the shipped UniFi package is authored and has no provenance manifest"
        )
    return package


class AuthoredUnifiTests(unittest.TestCase):
    """The package this repository ships is no longer a synchronization target."""

    def test_the_shipped_descriptor_is_authored(self) -> None:
        config = port_config.load("unifi", ROOT)
        self.assertTrue(config.is_authored)
        self.assertIsNone(config.source)
        self.assertIsNone(config.custody)
        self.assertFalse((ROOT / "plugins" / "unifi" / "PROVENANCE.json").is_file())

    def test_sync_refuses_the_shipped_descriptor(self) -> None:
        with self.assertRaises(svs.SyncError) as caught:
            svs.load_config("unifi", ROOT)
        self.assertIn("authored", str(caught.exception))


class ShippedPackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.package = _skip_unless_shipped(self)

    def test_provenance_pins_the_corrected_revision(self) -> None:
        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        commit = manifest["source_commit"]
        self.assertRegex(commit, r"^[0-9a-f]{40}$")
        self.assertFalse(
            commit.startswith(FORBIDDEN_REVISION_PREFIX),
            "requirement R3 forbids pinning the revision before the upstream repair",
        )
        self.assertEqual(commit, CORRECTED_REVISION)
        self.assertEqual(manifest["source_repository"], CONFIG.source.repository)

    def test_the_custody_table_agrees_with_the_recorded_classification(self) -> None:
        """The generator and the shipped manifest must not disagree about custody.

        A path the manifest records `target-owned` while the table still lists
        it as an upstream byte copy is a package whose own derivation tool would
        revert it on the next run. This compares every entry in the table
        against the classification the shipped `PROVENANCE.json` records, so the
        contradiction cannot come back at any path, not just this one.
        """
        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        recorded = {entry["path"]: entry["classification"] for entry in manifest["files"]}
        expected: dict[str, str] = {}
        for relative in CONFIG.custody.byte_copies:
            expected[relative] = check_repo.BYTE_COPY
        for relative in CONFIG.custody.client_byte_copies:
            expected[f"{CONFIG.source.client_extension_dir}/{relative}"] = check_repo.BYTE_COPY
        for relative in CONFIG.custody.entrypoint_transforms:
            expected[relative] = check_repo.TRANSFORM
        expected[f"{CONFIG.source.client_extension_dir}/plugin.json"] = check_repo.TRANSFORM
        for relative in CONFIG.custody.superseded_by_target_owned:
            expected[relative] = check_repo.TARGET_OWNED

        for path, classification in expected.items():
            with self.subTest(path=path):
                self.assertEqual(
                    recorded.get(path),
                    classification,
                    f"the custody table in {svs.GENERATED_BY} and PROVENANCE.json disagree "
                    f"about {path}",
                )

        for relative in CONFIG.custody.dropped_from_source:
            with self.subTest(dropped=relative):
                self.assertNotIn(relative, recorded)

    def test_portable_manifest_carries_the_canonical_schema_and_a_conformant_name(self) -> None:
        manifest = json.loads((self.package / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["$schema"], check_repo.PLUGIN_SCHEMA)
        self.assertEqual(manifest["name"], CONFIG.name)
        self.assertEqual(manifest["name"], self.package.name)
        errors = check_repo.check_plugin_manifests(ROOT)
        # The run plan's landing model lets a synchronized tree land before the
        # target-owned portable manifest its own lane authors (Lane B). That
        # interim state is legitimate only while it names exactly the packages
        # whose manifest is missing -- the same condition the port-descriptor
        # gate reports -- never a defect in a manifest a package ships.
        incomplete = [
            config
            for config in port_config.load_all(ROOT)
            if config.package_directory.is_dir() and not config.manifest_path.is_file()
        ]
        for error in errors:
            self.assertTrue(
                any(config.package_root in error for config in incomplete),
                f"check_plugin_manifests reported a defect the landing model does not "
                f"expect: {error}",
            )

    def test_the_claude_manifest_is_not_at_the_plugin_root(self) -> None:
        self.assertTrue((self.package / CONFIG.source.client_extension_dir / "plugin.json").is_file())
        root_manifest = json.loads((self.package / "plugin.json").read_text(encoding="utf-8"))
        self.assertIn("$schema", root_manifest, "the plugin root carries the portable manifest")
        self.assertFalse((self.package / ".claude-plugin").exists())

    def test_portable_skill_frontmatter_conforms(self) -> None:
        skills = sorted(path for path in (self.package / "skills").iterdir() if path.is_dir())
        self.assertEqual([path.name for path in skills], ["unifi-network", "unifi-protect"])
        for skill in skills:
            fields = check_repo.read_frontmatter((skill / "SKILL.md").read_text(encoding="utf-8"))
            self.assertIsNotNone(fields, f"missing frontmatter in {skill.name}")
            assert fields is not None
            self.assertEqual(fields.get("name"), skill.name)
            for field in fields:
                self.assertIn(field, check_repo.SKILL_FRONTMATTER_FIELDS)
        self.assertEqual(check_repo.check_skill_frontmatter(ROOT), [])

    def test_no_fleet_commons_shim_is_shipped(self) -> None:
        self.assertEqual([str(p) for p in self.package.rglob("fleet_commons_shim.py")], [])

    def test_no_shipped_client_still_imports_the_dropped_shim(self) -> None:
        """The file being absent is not the guarantee; nothing importing it is.

        Matched against code rather than against the whole file, because the
        rewritten block keeps a comment naming the shim it replaced, and that
        sentence is the reason a later reader will not put the import back.
        """
        for relative in CONFIG.custody.entrypoint_transforms:
            with self.subTest(client=relative):
                body = (self.package / relative).read_text(encoding="utf-8")
                self.assertIsNone(SHIM_USE.search(body), f"{relative} still reaches for the shim")

    def test_shipped_clients_are_transforms_and_the_bundle_they_import_exists(self) -> None:
        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        entries = {entry["path"]: entry for entry in manifest["files"]}
        for relative in CONFIG.custody.entrypoint_transforms:
            with self.subTest(client=relative):
                entry = entries[relative]
                self.assertEqual(entry["classification"], check_repo.TRANSFORM)
                self.assertEqual(entry["transform"], svs.BUNDLED_TRANSFORM_NAME)
        for relative in CONFIG.custody.entrypoint_transforms:
            with self.subTest(client=relative):
                bundled = bundle_beside(Path(relative))
                self.assertTrue(
                    (self.package / bundled).is_file(),
                    f"{relative} imports a bundle nothing wrote: {bundled}",
                )
                self.assertEqual(entries[bundled]["classification"], check_repo.TARGET_OWNED)

    def test_the_declaration_writes_a_bundle_beside_every_client_that_imports_one(self) -> None:
        """The join U3's bundler and U10's synchronization each own one half of.

        The rewrite points every client at a sibling ``_bundled`` directory. The
        build declaration is what puts a module there. When the two sets differ,
        the package ships a client importing a path nothing generates -- which
        is the defect this whole transform exists to close -- so they are
        compared directly rather than left to be noticed at run time.
        """
        declaration = json.loads(
            (self.package / "fleet-bundle.json").read_text(encoding="utf-8")
        )
        declared = {
            destination
            for module in declaration["modules"]
            for destination in module["destinations"]
        }
        resolved = {
            bundle_beside(Path(relative)) for relative in CONFIG.custody.entrypoint_transforms
        }
        self.assertTrue(
            resolved <= declared,
            f"clients resolve {sorted(resolved - declared)}, which fleet-bundle.json "
            "does not declare",
        )


# --- the shipped mission-control package ----------------------------------------


#: The audited mission-control pin (run plan R4; descriptor provenance notes).
#: Pinned here on purpose: moving it is a deliberate act that has to change a
#: test, not a silent drift.
MISSION_CONTROL_PIN = "3b2b7083fdda8e39e213b5f4acf9f8301d60dd52"
MISSION_CONTROL_SKILLS = ("board", "flow", "issues", "labels", "metrics", "milestones", "rollout")


def _skip_unless_mission_control_shipped(test: unittest.TestCase) -> Path:
    package = ROOT / "plugins" / "mission-control"
    if not (package / "PROVENANCE.json").is_file():
        test.skipTest(
            "mission-control is authored here and has no provenance manifest; "
            "the custody assertions in this class describe the derived tree"
        )
    return package


class AuthoredMissionControlTests(unittest.TestCase):
    """The package is maintained here. Custody assertions above stay on the derived shape."""

    def test_the_package_is_authored_without_a_provenance_manifest(self) -> None:
        config = port_config.load("mission-control", ROOT)
        self.assertTrue(config.is_authored)
        package = ROOT / "plugins" / "mission-control"
        self.assertFalse((package / "PROVENANCE.json").is_file())
        manifest = json.loads((package / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "2.23.0")
        source = (package / "scripts" / "sdlc_manager.py").read_text(encoding="utf-8")
        self.assertNotIn("import fleet_commons_shim", source)


class MissionControlShippedTests(unittest.TestCase):
    """The synchronized mission-control tree: child #13's custody outcomes on the real package."""

    def setUp(self) -> None:
        self.package = _skip_unless_mission_control_shipped(self)
        self.config = svs.load_config("mission-control", ROOT)
        self.manifest = json.loads(
            (self.package / "PROVENANCE.json").read_text(encoding="utf-8")
        )

    def test_provenance_pins_the_audited_revision(self) -> None:
        self.assertEqual(self.manifest["source_commit"], MISSION_CONTROL_PIN)
        self.assertEqual(self.manifest["source_version"], "2.15.2")
        self.assertEqual(self.manifest["source_repository"], self.config.source.repository)

    def test_the_transformed_entrypoints_resolve_the_bundle_and_never_the_shim(self) -> None:
        """Import-line correctness is assertable now; the bundle itself lands with Lane C.

        The two rules land the bundle directory differently: the split rule
        inserts it at module scope, the guarded rule moves the existing
        function-local binding's value, which the guarded insert then uses.
        """
        bundled = f'"{svs.BUNDLE_DIRECTORY_NAME}"'
        expected = {
            "scripts/executor_profile_lint.py": (
                svs.SPLIT_BUNDLED_TRANSFORM_NAME,
                (
                    f"sys.path.insert(0, str(Path(__file__).resolve().parent / {bundled}))",
                    "import tier_palette",
                    "palette = tier_palette",
                ),
            ),
            "scripts/sdlc_manager.py": (
                svs.GUARDED_BUNDLED_TRANSFORM_NAME,
                (
                    f"scripts_dir = str(Path(__file__).resolve().parent / {bundled})",
                    "sys.path.insert(0, scripts_dir)",
                    "import intent_envelope",
                    "return intent_envelope",
                ),
            ),
        }
        entries = {entry["path"]: entry for entry in self.manifest["files"]}
        for relative, (rule_name, fragments) in expected.items():
            with self.subTest(client=relative):
                body = (self.package / relative).read_text(encoding="utf-8")
                self.assertIsNone(
                    SHIM_USE.search(body), f"{relative} still reaches for the shim"
                )
                for fragment in fragments:
                    self.assertIn(fragment, body)
                entry = entries[relative]
                self.assertEqual(entry["classification"], check_repo.TRANSFORM)
                self.assertEqual(entry["transform"], rule_name)
                self.assertEqual(
                    entry["transform_version"], svs.TRANSFORM_RULES[rule_name].version
                )
                for field in ("source_sha256", "sha256"):
                    self.assertRegex(entry[field], r"^[0-9a-f]{64}$")
                self.assertNotEqual(
                    entry["source_sha256"], entry["sha256"], "the rewrite changed no byte"
                )

    def test_all_seven_skills_fold_when_to_use_under_metadata(self) -> None:
        entries = {entry["path"]: entry for entry in self.manifest["files"]}
        for skill in MISSION_CONTROL_SKILLS:
            with self.subTest(skill=skill):
                relative = f"skills/{skill}/SKILL.md"
                text = (self.package / relative).read_text(encoding="utf-8")
                fields = check_repo.read_frontmatter(text)
                self.assertIsNotNone(fields, f"missing frontmatter in {relative}")
                assert fields is not None
                self.assertEqual(fields.get("name"), skill)
                self.assertNotIn("when_to_use", fields, "the key stayed at top level")
                self.assertIn("metadata", fields)
                for field in fields:
                    self.assertIn(field, check_repo.SKILL_FRONTMATTER_FIELDS)
                # The fold preserved the key's content.
                self.assertIn("Use this skill when the user wants to:", text)
                self.assertNotIn("\nwhen_to_use:", text)
                entry = entries[relative]
                self.assertEqual(entry["classification"], check_repo.TRANSFORM)
                self.assertEqual(entry["transform"], svs.FRONTMATTER_TRANSFORM_NAME)

    def test_the_shim_is_dropped_with_its_reason_recorded(self) -> None:
        shim = [
            entry
            for entry in self.manifest["removed_from_source"]
            if entry["source_path"] == "plugins/mission-control/scripts/fleet_commons_shim.py"
        ]
        self.assertEqual(len(shim), 1)
        self.assertTrue(shim[0]["reason"].strip())
        self.assertEqual([str(path) for path in self.package.rglob("fleet_commons_shim.py")], [])

    def test_the_client_custody_files_land_under_the_extension_directory(self) -> None:
        for relative in self.config.custody.client_byte_copies:
            with self.subTest(file=relative):
                target = self.package / self.config.source.client_extension_dir / relative
                self.assertTrue(target.is_file(), f"client-custody file missing: {relative}")
        relocated = self.package / self.config.source.client_extension_dir / "plugin.json"
        self.assertTrue(relocated.is_file())
        self.assertFalse((self.package / ".claude-plugin").exists())

    def test_mission_control_skills_matches_the_shipped_roster(self) -> None:
        """U4c roster confirmation, re-derived against the shipped tree rather
        than copied forward: a removed skill would fail the frontmatter checks
        above, but an added skill would silently go unchecked, so the tuple and
        the shipped directories must be the same set in both directions."""
        skill_dirs = sorted(
            path.name
            for path in (self.package / "skills").iterdir()
            if path.is_dir()
        )
        self.assertEqual(sorted(MISSION_CONTROL_SKILLS), skill_dirs)
        for skill in skill_dirs:
            with self.subTest(skill=skill):
                self.assertTrue(
                    (self.package / "skills" / skill / "SKILL.md").is_file(),
                    f"skill roster entry {skill} carries no SKILL.md",
                )

    def test_the_custody_table_agrees_with_the_recorded_classification(self) -> None:
        """F45: the mission-control custody table and the shipped provenance
        manifest must not disagree, mirroring the unifi custody-agreement
        test — a path the table still lists as a byte copy while the manifest
        records a transform would be reverted by the next synchronization."""
        recorded = {entry["path"]: entry for entry in self.manifest["files"]}
        expected: dict[str, str] = {}
        for relative in self.config.custody.byte_copies:
            expected[relative] = check_repo.BYTE_COPY
        for relative in self.config.custody.client_byte_copies:
            expected[f"{self.config.source.client_extension_dir}/{relative}"] = (
                check_repo.BYTE_COPY
            )
        for transform in self.config.custody.entrypoint_transforms:
            expected[transform] = check_repo.TRANSFORM
        expected[f"{self.config.source.client_extension_dir}/plugin.json"] = check_repo.TRANSFORM
        for relative in self.config.custody.superseded_by_target_owned:
            expected[relative] = check_repo.TARGET_OWNED
        for path, classification in expected.items():
            with self.subTest(path=path):
                self.assertEqual(
                    recorded[path]["classification"],
                    classification,
                    f"the custody table and PROVENANCE.json disagree about {path}",
                )
        for relative in self.config.custody.dropped_from_source:
            with self.subTest(dropped=relative):
                self.assertNotIn(relative, recorded)

    def test_the_package_root_paths_record_the_marker_rule_at_the_registered_version(self) -> None:
        """F45: each path the marker rule's site-count table covers is recorded
        in the provenance manifest as a transform under the rule's registered
        name and version, so a table row with no descriptor custody — or a
        descriptor path with no table row — fails here instead of at --check."""
        recorded = {entry["path"]: entry for entry in self.manifest["files"]}
        declared = {
            path
            for path in self.config.custody.entrypoint_transforms
            if self.config.custody.entrypoint_rules.get(path)
            == svs.PACKAGE_ROOT_MARKER_TRANSFORM_NAME
        }
        self.assertEqual(
            declared, set(svs.PACKAGE_ROOT_MARKER_SITE_COUNTS["mission-control"])
        )
        for path in svs.PACKAGE_ROOT_MARKER_SITE_COUNTS["mission-control"]:
            with self.subTest(path=path):
                self.assertEqual(
                    recorded[path]["classification"], check_repo.TRANSFORM
                )
                self.assertEqual(
                    recorded[path]["transform"], svs.PACKAGE_ROOT_MARKER_TRANSFORM_NAME
                )
                self.assertEqual(
                    recorded[path]["transform_version"],
                    svs.PACKAGE_ROOT_MARKER_TRANSFORM_VERSION,
                )

    def test_pyyaml_stays_required_at_module_scope(self) -> None:
        """U4c PyYAML confirmation on the resynchronized package. Upstream
        filing #828 deferred only sdlc_manager.py's import into a function;
        these two module-scope imports still make PyYAML genuinely required,
        so the CI install line must keep it — dropping it would break the
        package suite in continuous integration while passing locally. The
        assertion is anchored on the module-scope pattern, never a line
        number, because line numbers may move at the next pin."""
        module_scope_import = re.compile(r"^import yaml$", re.MULTILINE)
        for relative in (
            "scripts/sync_template_docs.py",
            "tests/test_template_sync.py",
        ):
            with self.subTest(file=relative):
                body = (self.package / relative).read_text(encoding="utf-8")
                self.assertRegex(
                    body,
                    module_scope_import,
                    f"{relative} no longer imports yaml at module scope; "
                    "re-read upstream filing #828 before touching the CI install line",
                )

    def test_the_ci_dependency_list_keeps_pyyaml(self) -> None:
        """F46: the PyYAML confirmation is anchored on what CI actually
        installs. That list moved out of the workflow's `run:` line and into
        `requirements-plugin-tests.txt`, so twelve package-import branches can
        append a test-time package without twelve conflicts on one line. The
        guard follows it: the requirement is still that something CI installs
        names pyyaml, and both halves are checked — the file names it, and the
        job installs that file — so neither a requirements file nobody installs
        nor an install of a file that lost the entry can satisfy it."""
        requirements = ROOT / "requirements-plugin-tests.txt"
        self.assertTrue(
            requirements.is_file(),
            "the plugin-test dependency list is missing; the package still imports "
            "yaml at module scope (see the confirmation beside this test)",
        )
        listed = {
            line.strip().lower()
            for line in requirements.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        }
        self.assertIn(
            "pyyaml",
            listed,
            "the plugin-test dependency list no longer names pyyaml; the package "
            "still imports it at module scope",
        )
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertRegex(
            ci,
            r"(?m)^\s*(?:run:|\s+)?.*pip install -r requirements-plugin-tests\.txt",
            "no CI step installs the plugin-test dependency list, so naming pyyaml "
            "in it would install nothing",
        )


# --- parser-to-parser command surface ------------------------------------------


class _CapturedParser(Exception):
    def __init__(self, parser: argparse.ArgumentParser) -> None:
        super().__init__("parser captured")
        self.parser = parser


def _stub(name: str, **attributes: object) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


@contextlib.contextmanager
def _client_import_environment():
    """Make both clients importable without third-party packages or the shim.

    The clients import ``requests`` and ``urllib3`` for transport and reach the
    shared retry primitive two different ways: upstream through
    ``fleet_commons_shim``, and here through the generated Fleet Core bundle the
    ``resolve-bundled-fleet-module`` transform points at. Both names are stood
    in, because this comparison copies each client to a temporary directory,
    where neither the shim nor the package's bundle directory is reachable.
    None of it participates in building the argument parser, so inert modules
    let the command surface be read on both sides under one rule. That the real
    bundled import resolves from the real package path is a different question,
    and ``tests/test_client_entrypoints.py`` answers it by running the shipped
    scripts where they actually live.
    """
    names = ("requests", "urllib3", "urllib3.exceptions", "fleet_commons_shim", "retry_backoff")
    saved_modules = {name: sys.modules.get(name) for name in names}
    saved_path = list(sys.path)
    exceptions = _stub(
        "urllib3.exceptions",
        InsecureRequestWarning=type("InsecureRequestWarning", (Warning,), {}),
    )
    retry = _stub("retry_backoff", retry_with_backoff=lambda *a, **k: None)
    sys.modules["urllib3.exceptions"] = exceptions
    sys.modules["urllib3"] = _stub(
        "urllib3", exceptions=exceptions, disable_warnings=lambda *a, **k: None
    )
    sys.modules["requests"] = _stub(
        "requests",
        request=lambda *a, **k: None,
        Session=object,
        exceptions=_stub("requests.exceptions"),
    )
    sys.modules["fleet_commons_shim"] = _stub("fleet_commons_shim", load=lambda name: retry)
    sys.modules["retry_backoff"] = retry
    try:
        yield
    finally:
        sys.path[:] = saved_path
        for name, module in saved_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def _subparser_choices(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


def command_surface(source: bytes, module_name: str) -> dict[str, list[str]]:
    """Build a client's real argparse parser and read its command surface.

    ``main()`` builds every subparser before it calls ``parse_args``, so
    intercepting that call yields the finished parser without running any
    command. The surface is read from the parser objects rather than from the
    documentation, which is the comparison the parity obligation asks for.
    """
    original = argparse.ArgumentParser.parse_args

    def capture(self, *arguments, **keywords):  # type: ignore[no-untyped-def]
        raise _CapturedParser(self)

    with _client_import_environment(), tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / f"{module_name}.py"
        path.write_bytes(source)
        specification = importlib.util.spec_from_file_location(module_name, path)
        assert specification is not None and specification.loader is not None
        module = importlib.util.module_from_spec(specification)
        sys.modules[module_name] = module
        argparse.ArgumentParser.parse_args = capture  # type: ignore[method-assign]
        try:
            specification.loader.exec_module(module)
            try:
                module.main()
            except _CapturedParser as captured:
                parser = captured.parser
            else:  # pragma: no cover - main() must reach parse_args
                raise AssertionError(f"{module_name} did not build a parser")
        finally:
            argparse.ArgumentParser.parse_args = original  # type: ignore[method-assign]
            sys.modules.pop(module_name, None)

    surface: dict[str, list[str]] = {}
    for group, group_parser in _subparser_choices(parser).items():
        actions = _subparser_choices(group_parser)
        if not actions:
            surface[group] = sorted(
                {flag for action in group_parser._actions for flag in action.option_strings}
            )
            continue
        for action_name, action_parser in actions.items():
            surface[f"{group} {action_name}"] = sorted(
                {flag for action in action_parser._actions for flag in action.option_strings}
            )
    return surface


def _upstream_checkout() -> Path | None:
    override = os.environ.get("UNIFI_CLAUDE_CHECKOUT")
    candidates = [Path(override)] if override else []
    candidates.append(ROOT.parent / "infiquetra-claude-plugins")
    for candidate in candidates:
        if (candidate / ".git").exists():
            return candidate
    return None


CLIENTS = (
    (
        "skills/unifi-network/scripts/unifi_network_client.py",
        NETWORK_ACTIONS,
        NETWORK_RESOURCE_GROUPS,
    ),
    (
        "skills/unifi-protect/scripts/unifi_protect_client.py",
        PROTECT_ACTIONS,
        PROTECT_RESOURCE_GROUPS,
    ),
)


class CommandSurfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.package = _skip_unless_shipped(self)

    def test_ported_clients_carry_the_command_surface_the_parity_inventory_names(self) -> None:
        for relative, actions, groups in CLIENTS:
            with self.subTest(client=relative):
                name = Path(relative).stem
                surface = command_surface((self.package / relative).read_bytes(), f"ported_{name}")
                self.assertEqual(len(surface), actions)
                self.assertEqual(len({key.split(" ", 1)[0] for key in surface}), groups)

    def test_ported_command_surface_equals_the_upstream_surface(self) -> None:
        checkout = _upstream_checkout()
        if checkout is None:
            self.skipTest("no infiquetra-claude-plugins checkout is reachable from here")
        manifest = json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))
        commit = manifest["source_commit"]
        try:
            svs.resolve_commit(checkout, commit)
        except svs.SyncError:
            self.skipTest(f"the reachable checkout does not carry {commit}")
        for relative, actions, _groups in CLIENTS:
            with self.subTest(client=relative):
                name = Path(relative).stem
                upstream = command_surface(
                    svs.read_source_file(CONFIG, checkout, commit, relative), f"upstream_{name}"
                )
                ported = command_surface(
                    (self.package / relative).read_bytes(), f"ported_{name}"
                )
                differences = [
                    key
                    for key in sorted(set(upstream) | set(ported))
                    if upstream.get(key) != ported.get(key)
                ]
                self.assertEqual(differences, [])
                self.assertEqual(len(upstream), actions)


class MissionControlVerbSurfaceTest(unittest.TestCase):
    """F17: the declared verb split is joined to the live argparse surface.

    `assessment.mutating_operations` is the only functioning half of the
    live-write gate (no mission-control subcommand accepts --confirm), and a
    verb absent from the audited lists is treated as read-only and permitted
    to run against real GitHub. This test builds sdlc_manager's real parser
    and asserts every group/action token is classified in
    MUTATING_VERBS | READ_ONLY_VERBS, so an upstream verb arriving
    unclassified fails at resync time rather than defaulting to read-only."""

    def test_every_verb_is_declared_mutating_or_read_only(self) -> None:
        package_scripts = str(ROOT / "plugins" / "mission-control" / "scripts")
        if package_scripts not in sys.path:
            sys.path.insert(0, package_scripts)
        import sdlc_manager  # noqa: E402

        original = argparse.ArgumentParser.parse_args

        def capture(self, *arguments, **keywords):  # type: ignore[no-untyped-def]
            raise _CapturedParser(self)

        argparse.ArgumentParser.parse_args = capture  # type: ignore[method-assign]
        try:
            try:
                sdlc_manager.main()
            except _CapturedParser as captured:
                parser = captured.parser
            else:  # pragma: no cover - main() must reach parse_args
                raise AssertionError("sdlc_manager.main() did not build a parser")
        finally:
            argparse.ArgumentParser.parse_args = original  # type: ignore[method-assign]

        tests_dir = str(ROOT / "tests")
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        import test_mission_control_readme  # noqa: E402

        declared = test_mission_control_readme.MUTATING_VERBS | test_mission_control_readme.READ_ONLY_VERBS
        checked = 0
        for group, group_parser in _subparser_choices(parser).items():
            for action in _subparser_choices(group_parser):
                token = action
                with self.subTest(verb=f"{group} {token}"):
                    self.assertIn(
                        token,
                        declared,
                        f"the verb {group} {token} is exposed by the CLI parser but "
                        "declared neither mutating nor read-only; classify it deliberately",
                    )
                checked += 1
        self.assertGreater(checked, 0, "the parser exposed no verbs at all")



# --- bare Agent Skills upstreams and the third-party skill rules -----------------


VENDOR_PACKAGE = "vendor-example"
VENDOR_REPOSITORY = "https://example.invalid/upstream/agent-skills"
VENDOR_PINS = {"@playwright/cli": "0.1.1", "impeccable": "2.3.4"}

#: Every safety field declared empty: the fixture package ships no executable,
#: so there is nothing for an assessment to strip, scope, or invoke.
VENDOR_ASSESSMENT = {
    "credential_prefixes": [],
    "package_scripts": [],
    "mutating_operations": [],
    "entrypoints": [],
    "declared_none": list(port_config.SAFETY_FIELDS),
}


def vendor_document(
    *,
    source: dict[str, object] | None = None,
    custody: dict[str, object] | None = None,
    installation: dict[str, object] | None = None,
) -> dict[str, object]:
    """A descriptor for a package derived from a bare Agent Skills upstream."""
    document: dict[str, object] = {
        "schema_version": port_config.SCHEMA_VERSION,
        "package": VENDOR_PACKAGE,
        "package_root": f"plugins/{VENDOR_PACKAGE}",
        "source": {
            "repository": VENDOR_REPOSITORY,
            "package_path": port_config.ROOT_PACKAGE_PATH,
            "layout": port_config.AGENT_SKILLS_LAYOUT,
            **(source or {}),
        },
        "custody": custody or {},
        "assessment": VENDOR_ASSESSMENT,
        "provenance": {"dropped_reason": "Upstream JavaScript is not carried."},
    }
    if installation is not None:
        document["installation"] = installation
    return document


def vendor_config(root: Path, **keywords: object) -> port_config.PortConfig:
    return port_config.parse(
        vendor_document(**keywords),  # type: ignore[arg-type]
        root=root,
        path=root / port_config.CONFIG_DIRECTORY_NAME / f"{VENDOR_PACKAGE}.json",
    )


def commit_files(directory: Path, files: dict[str, str], message: str = "fixture") -> str:
    """Write `files` at the root of a checkout, commit them, and return the commit."""
    directory.mkdir(parents=True, exist_ok=True)
    if not (directory / ".git").exists():
        git(directory, "init", "--quiet")
    for relative, body in files.items():
        write(directory / relative, body)
    git(directory, "add", "--all")
    git(directory, "commit", "--quiet", "--message", message)
    return git(directory, "rev-parse", "HEAD").strip()


def numbered_document(total: int, placed: dict[int, str]) -> str:
    """A document of `total` lines with the given text at the given line numbers."""
    lines = [f"Line {number} of the upstream skill." for number in range(1, total + 1)]
    for number, text in placed.items():
        lines[number - 1] = text
    return "\n".join(lines) + "\n"


def trim_footer(upstream_path: str, commands: tuple[str, ...] = ()) -> str:
    footer = (
        "\n---\n\n> Trimmed deterministically to stay within the 400-line skill budget. "
        f"Full upstream source: {VENDOR_REPOSITORY} ({upstream_path}).\n"
    )
    if commands:
        footer += ">\n> Pinned install commands from the trimmed section:\n>\n"
        footer += "".join(f"> - `{command}`\n" for command in commands)
    return footer


class VendorRuleFixture(unittest.TestCase):
    """A scratch repository root the third-party skill rules read a descriptor from."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name) / "target"
        self.package = self.root / "plugins" / VENDOR_PACKAGE
        self.package.mkdir(parents=True)

    def config(
        self, *, explicit_only: tuple[str, ...] = (), **source: object
    ) -> port_config.PortConfig:
        installation = None
        if explicit_only:
            # The descriptor validator only accepts an explicit-only skill the
            # package already carries.
            for skill in explicit_only:
                write(self.package / "skills" / skill / "SKILL.md", "---\nname: x\n---\n")
            installation = {"tiers": ["full"], "explicit_only_skills": list(explicit_only)}
        return vendor_config(self.root, source=source, installation=installation)

    def run_rule(
        self,
        name: str,
        body: str,
        config: port_config.PortConfig,
        target: str = "skills/example/SKILL.md",
        source_path: str | None = None,
    ) -> str:
        output = svs.TRANSFORM_RULES[name].run(
            body.encode("utf-8"), target, config=config, source_path=source_path or target
        )
        return output.decode("utf-8")

    def assert_refused(
        self,
        name: str,
        body: str,
        config: port_config.PortConfig,
        needle: str,
        target: str = "skills/example/SKILL.md",
    ) -> None:
        with self.assertRaises(svs.SyncError) as caught:
            self.run_rule(name, body, config, target)
        self.assertIn(needle, str(caught.exception))


class PinNpxPackageVersionRuleTests(VendorRuleFixture):
    """`pin-npx-package-version`: an `@latest` package spec becomes the audited version."""

    NAME = svs.PIN_NPX_TRANSFORM_NAME

    def test_pin_npx_package_version_rewrites_npx_pnpx_and_npm_global_latest_idempotently(
        self,
    ) -> None:
        config = self.config(semver_pins=VENDOR_PINS)
        body = (
            "# Install\n"
            "\n"
            "npx @playwright/cli@latest install\n"
            "npx -y impeccable@latest audit --fix\n"
            "npx --yes impeccable@latest\n"
            "pnpx impeccable@latest\n"
            "npm install -g @playwright/cli@latest\n"
            "npm i --global impeccable@latest\n"
            "Run `npx -y impeccable@latest`.\n"
            "    npx   -y   impeccable@latest\n"
            "The impeccable@latest tag moves with every release.\n"
        )
        expected = (
            "# Install\n"
            "\n"
            "npx @playwright/cli@0.1.1 install\n"
            "npx -y impeccable@2.3.4 audit --fix\n"
            "npx --yes impeccable@2.3.4\n"
            "pnpx impeccable@2.3.4\n"
            "npm install -g @playwright/cli@0.1.1\n"
            "npm i --global impeccable@2.3.4\n"
            "Run `npx -y impeccable@2.3.4`.\n"
            "    npx   -y   impeccable@2.3.4\n"
            # Prose with no package runner on the line is not an invocation.
            "The impeccable@latest tag moves with every release.\n"
        )
        first = self.run_rule(self.NAME, body, config)
        self.assertEqual(first, expected)
        # A second application over already-pinned bytes returns them unchanged.
        payload = first.encode("utf-8")
        rule = svs.TRANSFORM_RULES[self.NAME]
        self.assertIs(rule.run(payload, "skills/example/SKILL.md", config=config), payload)
        # Deterministic: the same input always gives the same output.
        self.assertEqual(self.run_rule(self.NAME, body, config), first)

    def test_pin_npx_package_version_fails_on_unpinned_latest_and_preserves_local_probe(
        self,
    ) -> None:
        config = self.config(semver_pins=VENDOR_PINS)
        probe = "npx --no-install playwright --version\n"
        body = "## Check\n" + probe + "npm install -g @playwright/cli@latest\n"
        output = self.run_rule(self.NAME, body, config)
        self.assertEqual(
            output, "## Check\n" + probe + "npm install -g @playwright/cli@0.1.1\n"
        )

        # A matched @latest package nobody audited stops the synchronization,
        # and the refusal names it.
        self.assert_refused(
            self.NAME,
            body + "npx -y some-other-tool@latest\n",
            config,
            "some-other-tool",
        )
        # Nothing to pin and nothing already pinned: the rule was selected for
        # a file it does nothing to.
        self.assert_refused(self.NAME, "## Check\n" + probe, config, "no @latest invocation")
        # An @latest spec beside a runner, in a shape the rule does not describe.
        for line in (
            "pnpm dlx impeccable@latest\n",
            "npx -p impeccable@latest impeccable audit\n",
            "bunx impeccable@latest\n",
        ):
            with self.subTest(line=line):
                self.assert_refused(self.NAME, body + line, config, "does not describe")
        # A descriptor with no pins at all has nothing to pin against.
        self.assert_refused(self.NAME, body, self.config(), "no source.semver_pins")
        # Called with the two bare arguments, the rule has no descriptor to read.
        with self.assertRaises(svs.SyncError) as caught:
            svs.TRANSFORM_RULES[self.NAME].apply(body.encode("utf-8"), "skills/example/SKILL.md")
        self.assertIn("reads the port descriptor", str(caught.exception))

    def test_a_longer_version_is_not_mistaken_for_the_pin(self) -> None:
        """`0.1.10` is not `0.1.1`: an invocation at another version is not "already pinned"."""
        config = self.config(semver_pins={"@playwright/cli": "0.1.1"})
        for other in ("0.1.10", "0.1.1-rc.1", "0.1.1.4"):
            with self.subTest(other=other):
                self.assert_refused(
                    self.NAME,
                    f"npm install -g @playwright/cli@{other}\n",
                    config,
                    "no @latest invocation",
                )

    def test_latest_is_matched_as_a_whole_registry_tag(self) -> None:
        """`latest.beta` is another tag: rewriting its start would emit `1.2.3.beta`."""
        config = self.config(semver_pins={"example": "1.2.3"})
        other_tags = (
            "npx example@latest.beta run\n"
            "npx -y example@latest-rc run\n"
            "pnpx example@latest_canary run\n"
            "npm install -g example@latest.1\n"
        )
        body = other_tags + "Then run npx example@latest.\nnpx example@latest... and so on\n"
        expected = other_tags + "Then run npx example@1.2.3.\nnpx example@1.2.3... and so on\n"
        output = self.run_rule(self.NAME, body, config)
        self.assertEqual(output, expected)
        self.assertNotIn("1.2.3.beta", output)
        self.assertEqual(self.run_rule(self.NAME, output, config), output)
        # The composite rule shares the rewrite, so it leaves the other tags alone too.
        document = "---\nname: example\ndescription: x\n---\n" + body
        self.assertEqual(
            self.run_rule(svs.VENDOR_SKILL_TRANSFORM_NAME, document, config),
            "---\nname: example\ndescription: x\n---\n" + expected,
        )
        # A file whose only spec is another tag holds nothing this rule pins.
        self.assert_refused(self.NAME, other_tags, config, "no @latest invocation")


VENDOR_FRONTMATTER_SOURCE = (
    "---\n"
    "name: Impeccable Design\n"
    "description: >\n"
    "  Polish an interface.\n"
    "  Second line.\n"
    "version: 2.1.0\n"
    "user-invocable: true\n"
    'argument-hint: "[target]"\n'
    "license: Apache-2.0\n"
    "compatibility:\n"
    "  - claude\n"
    "when_to_use: |\n"
    "  When the page looks bland.\n"
    "---\n"
    "\n"
    "# Body\n"
    "\n"
    "version: not frontmatter\n"
)

VENDOR_FRONTMATTER_OUTPUT = (
    "---\n"
    "name: impeccable\n"
    "description: >\n"
    "  Polish an interface.\n"
    "  Second line.\n"
    "metadata:\n"
    "  version: 2.1.0\n"
    "  user-invocable: true\n"
    '  argument-hint: "[target]"\n'
    "  upstream-compatibility:\n"
    "    - claude\n"
    "  when_to_use: |\n"
    "    When the page looks bland.\n"
    "license: Apache-2.0\n"
    "disable-model-invocation: true\n"
    "---\n"
    "\n"
    "# Body\n"
    "\n"
    "version: not frontmatter\n"
)


class AgentSkillFrontmatterRuleTests(VendorRuleFixture):
    """`normalize-agent-skill-frontmatter`: third-party frontmatter the gate accepts."""

    NAME = svs.AGENT_SKILL_FRONTMATTER_TRANSFORM_NAME
    TARGET = "skills/impeccable/SKILL.md"

    def test_normalize_agent_skill_frontmatter_folds_extra_keys_and_sets_explicit_only(
        self,
    ) -> None:
        config = self.config(explicit_only=("impeccable",))
        output = self.run_rule(self.NAME, VENDOR_FRONTMATTER_SOURCE, config, self.TARGET)
        self.assertEqual(output, VENDOR_FRONTMATTER_OUTPUT)

        # The repository gate reads the result as conforming frontmatter.
        fields = check_repo.read_frontmatter(output)
        assert fields is not None
        self.assertLessEqual(set(fields), set(check_repo.SKILL_FRONTMATTER_FIELDS))
        self.assertEqual(fields["name"], "impeccable")
        self.assertEqual(fields["disable-model-invocation"], "true")
        self.assertEqual(fields["description"], "Polish an interface. Second line.")
        # The body is carried verbatim, including a line that looks like a key.
        self.assertEqual(output.split("---\n", 2)[2], VENDOR_FRONTMATTER_SOURCE.split("---\n", 2)[2])

        # Idempotent: a second application returns the very same bytes.
        payload = output.encode("utf-8")
        rule = svs.TRANSFORM_RULES[self.NAME]
        self.assertIs(rule.run(payload, self.TARGET, config=config), payload)

    def test_upstream_allowed_tools_and_compatibility_are_folded_under_upstream_names(
        self,
    ) -> None:
        """A derived skill grants itself no tools and claims no Python floor."""
        source = (
            "---\n"
            "name: impeccable\n"
            "description: x\n"
            "allowed-tools: Bash(git *), Read\n"
            "compatibility: claude-code, codex\n"
            "metadata:\n"
            "  author: someone\n"
            "---\n"
            "allowed-tools: body text\n"
        )
        expected = (
            "---\n"
            "name: impeccable\n"
            "description: x\n"
            "metadata:\n"
            "  author: someone\n"
            "  upstream-allowed-tools: Bash(git *), Read\n"
            "  upstream-compatibility: claude-code, codex\n"
            "---\n"
            "allowed-tools: body text\n"
        )
        config = self.config()
        output = self.run_rule(self.NAME, source, config, self.TARGET)
        self.assertEqual(output, expected)
        fields = check_repo.read_frontmatter(output)
        assert fields is not None
        self.assertNotIn("allowed-tools", fields)
        self.assertNotIn("compatibility", fields)
        self.assertLessEqual(set(fields), set(check_repo.SKILL_FRONTMATTER_FIELDS))
        payload = output.encode("utf-8")
        self.assertIs(svs.TRANSFORM_RULES[self.NAME].run(payload, self.TARGET, config=config), payload)

        # A block-list value moves with its key, and a file with no metadata gains one.
        listed = "---\nname: impeccable\ndescription: x\nallowed-tools:\n  - Read\n  - Grep\n---\n"
        self.assertEqual(
            self.run_rule(self.NAME, listed, config, self.TARGET),
            "---\nname: impeccable\ndescription: x\nmetadata:\n"
            "  upstream-allowed-tools:\n    - Read\n    - Grep\n---\n",
        )

        # The composite rule a third-party skill normally selects folds them too.
        vendor = self.run_rule(svs.VENDOR_SKILL_TRANSFORM_NAME, source, config, self.TARGET)
        self.assertEqual(vendor, expected)

    def test_a_renamed_key_that_would_overwrite_another_value_is_refused(self) -> None:
        config = self.config()
        head = "---\nname: impeccable\ndescription: x\n"
        in_metadata = (
            f"{head}allowed-tools: Read\nmetadata:\n  upstream-allowed-tools: Grep\n---\n"
        )
        self.assert_refused(self.NAME, in_metadata, config, "upstream-allowed-tools")
        beside = f"{head}compatibility: claude\nupstream-compatibility: codex\n---\n"
        self.assert_refused(self.NAME, beside, config, "would move two top-level keys")
        # An upstream metadata.compatibility is upstream's own entry and is left alone.
        nested = f"{head}metadata:\n  compatibility: claude\n---\n"
        self.assertEqual(self.run_rule(self.NAME, nested, config, self.TARGET), nested)

    def test_a_skill_the_descriptor_does_not_list_gains_no_switch(self) -> None:
        output = self.run_rule(self.NAME, VENDOR_FRONTMATTER_SOURCE, self.config(), self.TARGET)
        self.assertEqual(
            output, VENDOR_FRONTMATTER_OUTPUT.replace("disable-model-invocation: true\n", "")
        )
        # An upstream switch the descriptor does not list is left for the
        # repository gate to report, never quietly removed.
        marked = VENDOR_FRONTMATTER_SOURCE.replace(
            "license: Apache-2.0\n", "license: Apache-2.0\ndisable-model-invocation: true\n"
        )
        self.assertIn(
            "disable-model-invocation: true\n",
            self.run_rule(self.NAME, marked, self.config(), self.TARGET),
        )

    def test_an_explicit_only_skill_stated_false_or_quoted_is_set_true(self) -> None:
        config = self.config(explicit_only=("impeccable",))
        for stated in ("false", '"true"', "true  # upstream note"):
            with self.subTest(stated=stated):
                body = (
                    "---\nname: impeccable\ndescription: x\n"
                    f"disable-model-invocation: {stated}\n---\nBody\n"
                )
                output = self.run_rule(self.NAME, body, config, self.TARGET)
                fields = check_repo.read_frontmatter(output)
                assert fields is not None
                self.assertEqual(fields["disable-model-invocation"], "true")
                if stated.startswith("true"):
                    self.assertEqual(output, body)  # already true: nothing to rewrite

    def test_keys_fold_into_an_existing_metadata_mapping_at_its_own_indentation(self) -> None:
        body = (
            "---\n"
            "name: mujoco\n"
            "description: Simulate physics.\n"
            "metadata:\n"
            "    author: deepmind\n"
            "    tags:\n"
            "        - physics\n"
            "version: 3.2.0\n"
            "---\n"
            "Body\n"
        )
        expected = (
            "---\n"
            "name: mujoco\n"
            "description: Simulate physics.\n"
            "metadata:\n"
            "    author: deepmind\n"
            "    tags:\n"
            "        - physics\n"
            "    version: 3.2.0\n"
            "---\n"
            "Body\n"
        )
        config = self.config()
        output = self.run_rule(self.NAME, body, config, "skills/mujoco/SKILL.md")
        self.assertEqual(output, expected)
        self.assertEqual(self.run_rule(self.NAME, output, config, "skills/mujoco/SKILL.md"), output)

    def test_a_comment_in_an_existing_metadata_mapping_does_not_set_the_indentation(self) -> None:
        """An indented comment is not an entry: the moved key lines up with the real ones."""
        config = self.config()
        head = "---\nname: mujoco\ndescription: Simulate physics.\nmetadata:\n"
        tail = "---\nBody\n"
        cases = {
            "a comment before the first entry": (
                "      # who maintains it\n  author: deepmind\n",
                "      # who maintains it\n  author: deepmind\n  version: 3.2.0\n",
            ),
            "a comment and a blank line after the last entry": (
                "    author: deepmind\n\n  # trailing note\n",
                "    author: deepmind\n\n  # trailing note\n    version: 3.2.0\n",
            ),
            "a mapping that holds only a comment": (
                "        # nothing recorded yet\n",
                "        # nothing recorded yet\n  version: 3.2.0\n",
            ),
            "a commented-out entry of the moved key's name": (
                "  # version: 1.0.0\n  author: deepmind\n",
                "  # version: 1.0.0\n  author: deepmind\n  version: 3.2.0\n",
            ),
        }
        for label, (children, folded) in cases.items():
            with self.subTest(label):
                body = f"{head}{children}version: 3.2.0\n{tail}"
                output = self.run_rule(self.NAME, body, config, "skills/mujoco/SKILL.md")
                self.assertEqual(output, f"{head}{folded}{tail}")
                # Every entry of the mapping, moved or original, stands at one depth.
                entries = [
                    line
                    for line in folded.splitlines()
                    if line.strip() and not line.lstrip().startswith("#")
                ]
                self.assertEqual(
                    len({len(line) - len(line.lstrip(" ")) for line in entries}), 1, entries
                )
                self.assertEqual(
                    self.run_rule(self.NAME, output, config, "skills/mujoco/SKILL.md"), output
                )

    def test_a_missing_name_is_added_and_a_non_skill_path_keeps_its_name(self) -> None:
        config = self.config()
        nameless = "---\ndescription: x\n---\nBody\n"
        self.assertEqual(
            self.run_rule(self.NAME, nameless, config, self.TARGET),
            "---\nname: impeccable\ndescription: x\n---\nBody\n",
        )
        # Only skills/<directory>/SKILL.md carries the directory's name; a
        # reference document below it keeps whatever name it states.
        reference = "---\nname: Upstream Title\nauthor: someone\n---\nBody\n"
        self.assertEqual(
            self.run_rule(self.NAME, reference, config, "skills/impeccable/references/guide.md"),
            "---\nname: Upstream Title\nmetadata:\n  author: someone\n---\nBody\n",
        )

    def test_crlf_line_endings_are_kept(self) -> None:
        body = "---\r\nname: Other\r\ndescription: x\r\nversion: 1\r\n---\r\nBody\r\n"
        self.assertEqual(
            self.run_rule(self.NAME, body, self.config(), self.TARGET),
            "---\r\nname: impeccable\r\ndescription: x\r\nmetadata:\r\n  version: 1\r\n---\r\nBody\r\n",
        )

    def test_shapes_the_rule_does_not_describe_are_refused(self) -> None:
        config = self.config()
        cases = {
            "expected a YAML frontmatter block": "# No frontmatter\n",
            "no closing ---": "---\nname: impeccable\ndescription: x\n",
            "stated more than once": "---\nname: a\nversion: 1\nversion: 2\n---\n",
            "cannot read frontmatter line 3": "---\nname: a\n- stray item\n---\n",
            "already has an entry of the same name": (
                "---\nname: a\nmetadata:\n  version: 1\nversion: 2\n---\n"
            ),
            "inline value": "---\nname: a\nmetadata: {author: x}\nversion: 2\n---\n",
            "mixed line endings": "---\r\nname: a\nversion: 2\r\n---\r\n",
        }
        for needle, body in cases.items():
            with self.subTest(needle=needle):
                self.assert_refused(self.NAME, body, config, needle, self.TARGET)
        # An inline metadata value is only a problem when something has to be
        # folded into it.
        untouched = "---\nname: impeccable\ndescription: x\nmetadata: {author: x}\n---\n"
        self.assertEqual(self.run_rule(self.NAME, untouched, config, self.TARGET), untouched)


class TrimSkillRuleTests(VendorRuleFixture):
    """`trim-skill-to-line-budget`: an over-long skill is cut at a heading boundary."""

    NAME = svs.TRIM_SKILL_TRANSFORM_NAME
    FRONTMATTER = {1: "---", 2: "name: example", 3: "description: Drive a browser.", 4: "---"}

    def test_trim_skill_to_line_budget_caps_overlong_skill_deterministically(self) -> None:
        config = self.config()
        body = numbered_document(
            497,
            {
                **self.FRONTMATTER,
                120: "## Setup",
                339: "",
                340: "### Recording",
                372: "```bash",
                374: "## a shell comment inside a fence, not a heading",
                376: "```",
                410: "## Install",
            },
        )
        output = self.run_rule(self.NAME, body, config, source_path="SKILL.md")

        # Cut before the last heading at or before line 380 that is outside a
        # code fence: line 340. The blank line above it goes too.
        kept = "".join(body.splitlines(keepends=True)[:338])
        self.assertEqual(output, kept + trim_footer("SKILL.md"))
        self.assertEqual(len(output.splitlines()), 342)
        self.assertLessEqual(len(output.splitlines()), svs.TRIM_MAX_OUTPUT_LINES)
        self.assertLessEqual(svs.TRIM_MAX_OUTPUT_LINES, check_repo.MAX_SKILL_LINES)
        self.assertNotIn("### Recording", output)

        # Deterministic, and idempotent: the output is within the budget, so a
        # second application returns the very same bytes.
        self.assertEqual(self.run_rule(self.NAME, body, config, source_path="SKILL.md"), output)
        payload = output.encode("utf-8")
        rule = svs.TRANSFORM_RULES[self.NAME]
        self.assertIs(
            rule.run(payload, "skills/example/SKILL.md", config=config, source_path="SKILL.md"),
            payload,
        )

    def test_a_document_within_the_budget_is_returned_unchanged(self) -> None:
        config = self.config()
        rule = svs.TRANSFORM_RULES[self.NAME]
        for total in (12, check_repo.MAX_SKILL_LINES):
            with self.subTest(total=total):
                payload = numbered_document(total, self.FRONTMATTER).encode("utf-8")
                self.assertIs(rule.run(payload, "skills/example/SKILL.md", config=config), payload)
        over = numbered_document(check_repo.MAX_SKILL_LINES + 1, self.FRONTMATTER)
        self.assertNotEqual(self.run_rule(self.NAME, over, config), over)

    def test_without_a_heading_in_range_the_cut_is_at_the_fixed_line(self) -> None:
        config = self.config(package_path="skills/example")
        # A heading before line 100 is too early to cut at.
        body = numbered_document(450, {**self.FRONTMATTER, 50: "## Early", 390: "## Late"})
        output = self.run_rule(self.NAME, body, config, source_path="SKILL.md")
        kept = "".join(body.splitlines(keepends=True)[: svs.TRIM_KEEP_LINES])
        # The footer names the full upstream path, package path included.
        self.assertEqual(output, kept + trim_footer("skills/example/SKILL.md"))
        self.assertEqual(len(output.splitlines()), 384)

    def test_a_cut_inside_a_code_fence_closes_the_fence(self) -> None:
        config = self.config()
        body = numbered_document(450, {**self.FRONTMATTER, 370: "~~~~text", 420: "~~~~"})
        output = self.run_rule(self.NAME, body, config, source_path="SKILL.md")
        lines = output.splitlines()
        self.assertEqual(lines[svs.TRIM_KEEP_LINES - 1], "Line 380 of the upstream skill.")
        self.assertEqual(lines[svs.TRIM_KEEP_LINES], "~~~~")
        self.assertTrue(output.endswith(trim_footer("SKILL.md")))
        self.assertEqual(len(lines), 385)

    def test_a_pinned_install_command_in_the_trimmed_part_is_kept_in_the_footer(self) -> None:
        config = self.config(semver_pins=VENDOR_PINS)
        placed = {
            **self.FRONTMATTER,
            300: "## Usage",
            415: "npm install -g @playwright/cli@0.1.1",
            416: "npm install -g @playwright/cli@0.1.1",
            417: "npx -y impeccable@2.3.4 audit",
        }
        output = self.run_rule(
            self.NAME, numbered_document(497, placed), config, source_path="SKILL.md"
        )
        self.assertTrue(
            output.endswith(
                trim_footer(
                    "SKILL.md",
                    ("npm install -g @playwright/cli@0.1.1", "npx -y impeccable@2.3.4 audit"),
                )
            )
        )
        # A command the kept part still states is not repeated in the footer.
        placed[200] = "npm install -g @playwright/cli@0.1.1"
        output = self.run_rule(
            self.NAME, numbered_document(497, placed), config, source_path="SKILL.md"
        )
        self.assertTrue(
            output.endswith(trim_footer("SKILL.md", ("npx -y impeccable@2.3.4 audit",)))
        )

    def test_the_footer_keeps_each_whole_pinned_command_once(self) -> None:
        """Arguments are part of the command: `install browser` is not `run --headed`."""
        config = self.config(semver_pins={"example": "1.2.3", **VENDOR_PINS})
        placed = {
            **self.FRONTMATTER,
            200: "Run `npx -y example@1.2.3 install browser` first.",
            300: "## Usage",
            # The same whole command the kept part states: not repeated.
            410: "Then run npx -y example@1.2.3 install browser.",
            411: "Use `npx -y example@1.2.3 run --headed` to watch.",
            412: "**npx -y example@1.2.3 run**",
            413: "```bash",
            414: "$ sudo npm install -g @playwright/cli@0.1.1 \\",
            415: "    --force",
            416: "PWDEBUG=1 npx -y example@1.2.3 run --headed",
            417: "```",
            # Stated twice in the removed part: listed once.
            418: "Use `npx -y example@1.2.3 run --headed` to watch.",
            419: "npx -y example@1.2.3",
            420: "Check the setup (npx -y example@1.2.3 doctor).",
        }
        output = self.run_rule(
            self.NAME, numbered_document(497, placed), config, source_path="SKILL.md"
        )
        self.assertTrue(
            output.endswith(
                trim_footer(
                    "SKILL.md",
                    (
                        "npx -y example@1.2.3 run --headed",
                        "npx -y example@1.2.3 run",
                        "sudo npm install -g @playwright/cli@0.1.1 --force",
                        "PWDEBUG=1 npx -y example@1.2.3 run --headed",
                        "npx -y example@1.2.3",
                        "npx -y example@1.2.3 doctor",
                    ),
                )
            ),
            output[-900:],
        )
        self.assertLessEqual(len(output.splitlines()), svs.TRIM_MAX_OUTPUT_LINES)
        self.assertEqual(self.run_rule(self.NAME, output, config, source_path="SKILL.md"), output)

    def test_a_removed_line_inside_a_fence_the_kept_part_opened_is_read_as_code(self) -> None:
        """The cut closes the fence, but the removed line was still code: the whole line."""
        config = self.config(semver_pins={"example": "1.2.3"})
        placed = {
            **self.FRONTMATTER,
            370: "```bash",
            385: "DEBUG=1 npx -y example@1.2.3 install browser",
            386: "echo `npx example@1.2.3 where`",
            387: "```",
        }
        output = self.run_rule(
            self.NAME, numbered_document(497, placed), config, source_path="SKILL.md"
        )
        self.assertIn("\n```\n\n---\n", output)
        self.assertTrue(
            output.endswith(
                "> - `DEBUG=1 npx -y example@1.2.3 install browser`\n"
                # A command with a backtick of its own takes a longer delimiter.
                "> - `` echo `npx example@1.2.3 where` ``\n"
            ),
            output[-400:],
        )

    def test_the_composite_rule_records_the_whole_command_it_pinned(self) -> None:
        config = self.config(semver_pins=VENDOR_PINS)
        placed = {
            **self.FRONTMATTER,
            300: "## Usage",
            410: "Run `npx -y impeccable@latest audit --fix` before review.",
            411: "Run `npx -y impeccable@latest polish` after it.",
        }
        output = self.run_rule(
            svs.VENDOR_SKILL_TRANSFORM_NAME,
            numbered_document(497, placed),
            config,
            source_path="SKILL.md",
        )
        self.assertTrue(
            output.endswith(
                trim_footer(
                    "SKILL.md",
                    ("npx -y impeccable@2.3.4 audit --fix", "npx -y impeccable@2.3.4 polish"),
                )
            ),
            output[-500:],
        )

    def test_a_frontmatter_block_longer_than_the_kept_part_is_refused(self) -> None:
        body = numbered_document(450, {1: "---", 2: "name: example", 390: "---"})
        self.assert_refused(self.NAME, body, self.config(), "cut inside frontmatter")


class VendorSkillCompositeRuleTests(VendorRuleFixture):
    """`normalize-vendor-skill`: frontmatter, then pinning, then the trim, in one rule."""

    NAME = svs.VENDOR_SKILL_TRANSFORM_NAME
    TARGET = "skills/playwright-cli/SKILL.md"

    def source(self) -> str:
        return numbered_document(
            497,
            {
                1: "---",
                2: "name: Playwright CLI",
                3: "description: Drive a browser from the terminal.",
                4: "version: 1.2.0",
                5: "allowed-tools: Bash(playwright-cli:*)",
                6: "---",
                150: "## Core workflow",
                360: "## Sessions",
                405: "## Installation",
                413: "npx --no-install playwright --version",
                419: "npm install -g @playwright/cli@latest",
            },
        )

    def test_normalize_vendor_skill_composite_is_idempotent(self) -> None:
        config = self.config(explicit_only=("playwright-cli",), semver_pins=VENDOR_PINS)
        source = self.source()
        output = self.run_rule(self.NAME, source, config, self.TARGET, "skills/cli/SKILL.md")

        # Step one: the frontmatter conforms and carries the explicit-only switch.
        fields = check_repo.read_frontmatter(output)
        assert fields is not None
        self.assertLessEqual(set(fields), set(check_repo.SKILL_FRONTMATTER_FIELDS))
        self.assertEqual(fields["name"], "playwright-cli")
        self.assertEqual(fields["disable-model-invocation"], "true")
        self.assertIn("metadata:\n  version: 1.2.0\n", output)

        # Steps two and three: the install command sat in the part the trim
        # removed, so the footer carries it at its audited version.
        self.assertNotIn("@latest", output)
        self.assertNotIn("## Sessions", output)
        self.assertTrue(
            output.endswith(
                trim_footer("skills/cli/SKILL.md", ("npm install -g @playwright/cli@0.1.1",))
            )
        )
        self.assertLessEqual(len(output.splitlines()), svs.TRIM_MAX_OUTPUT_LINES)

        # Idempotent: a second application returns the very same bytes.
        payload = output.encode("utf-8")
        rule = svs.TRANSFORM_RULES[self.NAME]
        self.assertIs(
            rule.run(payload, self.TARGET, config=config, source_path="skills/cli/SKILL.md"),
            payload,
        )
        # Deterministic from the source bytes alone.
        self.assertEqual(
            self.run_rule(self.NAME, source, config, self.TARGET, "skills/cli/SKILL.md"), output
        )

    def test_a_skill_with_no_install_command_passes_the_pinning_step(self) -> None:
        """Pins are stated per package; not every skill in the package has a command."""
        config = self.config(semver_pins=VENDOR_PINS)
        body = "---\nname: Other\ndescription: x\nversion: 1\n---\nNo commands here.\n"
        self.assertEqual(
            self.run_rule(self.NAME, body, config, self.TARGET),
            "---\nname: playwright-cli\ndescription: x\nmetadata:\n  version: 1\n---\n"
            "No commands here.\n",
        )
        # Selected on its own, the pinning rule refuses the same file.
        self.assert_refused(svs.PIN_NPX_TRANSFORM_NAME, body, config, "no @latest invocation")
        # The composite still refuses what the pinning step cannot pin.
        self.assert_refused(
            self.NAME, body + "npx -y unaudited@latest\n", config, "unaudited", self.TARGET
        )
        self.assert_refused(
            self.NAME, body + "pnpm dlx impeccable@latest\n", config, "does not describe",
            self.TARGET,
        )

    def test_without_pins_the_pinning_step_does_not_run(self) -> None:
        body = "---\nname: playwright-cli\ndescription: x\n---\nnpx -y impeccable@latest\n"
        self.assertEqual(self.run_rule(self.NAME, body, self.config(), self.TARGET), body)


WEAR_SKILL_SOURCE = (
    "---\n"
    "name: Wear Compose Material 3\n"
    "description: Build Wear OS screens with Compose Material 3.\n"
    "version: 1.4.0\n"
    "---\n"
    "\n"
    "# Wear Compose\n"
    "\n"
    "Run `npx -y impeccable@latest` to audit the screen.\n"
)

AGENT_SKILLS_UPSTREAM: dict[str, str] = {
    "README.md": "# upstream skills repository\n",
    "LICENSE.txt": "Apache License 2.0 fixture text\n",
    "wear/wear-compose-m3/SKILL.md": WEAR_SKILL_SOURCE,
    "wear/wear-compose-m3/references/tiles.md": "# Tiles\n",
    "wear/wear-compose-m3/scripts/helper.js": "console.log('not carried');\n",
    "wear/other-skill/SKILL.md": "---\nname: other-skill\ndescription: unrelated\n---\n",
}

AGENT_SKILLS_SOURCE = {
    "pinned_version": "2026.12.05",
    "included_prefixes": {
        "wear/wear-compose-m3": "skills/wear-compose-m3",
        "LICENSE.txt": "LICENSE.txt",
    },
    "semver_pins": {"impeccable": "2.3.4"},
}

AGENT_SKILLS_CUSTODY = {
    "byte_copies": ["LICENSE.txt", "wear/wear-compose-m3/references/tiles.md"],
    "entrypoint_transforms": [
        {"path": "wear/wear-compose-m3/SKILL.md", "rule": svs.VENDOR_SKILL_TRANSFORM_NAME}
    ],
    "dropped_from_source": ["wear/wear-compose-m3/scripts/helper.js"],
}

#: The manifests and documents a derived vendor package authors for itself.
#: Synchronization must record each as target-owned and never write over one.
TARGET_OWNED_MANIFESTS: dict[str, str] = {
    "plugin.json": json.dumps({"name": VENDOR_PACKAGE, "version": "0.1.0"}) + "\n",
    ".claude-plugin/plugin.json": json.dumps({"name": VENDOR_PACKAGE}) + "\n",
    ".codex-plugin/plugin.json": json.dumps({"name": VENDOR_PACKAGE}) + "\n",
    "README.md": "# the portable package's own readme\n",
}


class AgentSkillsLayoutSyncTests(unittest.TestCase):
    """End to end: a package derived from a bare Agent Skills repository root."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        base = Path(self._temporary.name)
        self.source = base / "upstream"
        self.target = base / "target"
        self.package = self.target / "plugins" / VENDOR_PACKAGE
        for relative, body in TARGET_OWNED_MANIFESTS.items():
            write(self.package / relative, body)
        self.commit = commit_files(self.source, AGENT_SKILLS_UPSTREAM)
        self.config = vendor_config(
            self.target, source=AGENT_SKILLS_SOURCE, custody=AGENT_SKILLS_CUSTODY
        )

    def synchronize(self, **keywords: object) -> tuple[list[str], str]:
        return svs.synchronize(
            self.config, self.source, self.commit, root=self.target, **keywords  # type: ignore[arg-type]
        )

    def manifest(self) -> dict[str, object]:
        return json.loads((self.package / "PROVENANCE.json").read_text(encoding="utf-8"))

    def test_agent_skills_layout_syncs_mapped_skills_and_preserves_target_owned_manifests(
        self,
    ) -> None:
        written, resolved = self.synchronize()
        self.assertEqual(resolved, self.commit)
        self.assertEqual(
            written,
            [
                "LICENSE.txt",
                "PROVENANCE.json",
                "skills/wear-compose-m3/SKILL.md",
                "skills/wear-compose-m3/references/tiles.md",
            ],
        )

        # Each upstream path landed at its mapped portable path.
        self.assertEqual(
            (self.package / "LICENSE.txt").read_text(encoding="utf-8"),
            AGENT_SKILLS_UPSTREAM["LICENSE.txt"],
        )
        self.assertEqual(
            (self.package / "skills/wear-compose-m3/references/tiles.md").read_text("utf-8"),
            "# Tiles\n",
        )
        skill = (self.package / "skills/wear-compose-m3/SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(
            skill,
            "---\n"
            "name: wear-compose-m3\n"
            "description: Build Wear OS screens with Compose Material 3.\n"
            "metadata:\n"
            "  version: 1.4.0\n"
            "---\n"
            "\n"
            "# Wear Compose\n"
            "\n"
            "Run `npx -y impeccable@2.3.4` to audit the screen.\n",
        )
        # Nothing arrived under its upstream path, the dropped script was not
        # carried, and the sibling skill outside every prefix was never read.
        self.assertFalse((self.package / "wear").exists())
        self.assertFalse((self.package / "skills/wear-compose-m3/scripts").exists())
        self.assertFalse((self.package / "skills/other-skill").exists())

        # The package's own manifests and readme are untouched.
        for relative, body in TARGET_OWNED_MANIFESTS.items():
            with self.subTest(target_owned=relative):
                self.assertEqual((self.package / relative).read_text(encoding="utf-8"), body)

        manifest = self.manifest()
        self.assertEqual(manifest["source_repository"], VENDOR_REPOSITORY)
        self.assertEqual(manifest["source_commit"], self.commit)
        self.assertEqual(manifest["source_version"], "2026.12.05")
        self.assertEqual(manifest["source_package_path"], ".")
        files = {entry["path"]: entry for entry in manifest["files"]}  # type: ignore[union-attr]
        # Provenance records the true upstream path beside the mapped one, and
        # a root package path never puts './' in front of it.
        self.assertEqual(
            {path: entry.get("source_path") for path, entry in files.items()},
            {
                "LICENSE.txt": "LICENSE.txt",
                "skills/wear-compose-m3/SKILL.md": "wear/wear-compose-m3/SKILL.md",
                "skills/wear-compose-m3/references/tiles.md": (
                    "wear/wear-compose-m3/references/tiles.md"
                ),
                **{relative: None for relative in TARGET_OWNED_MANIFESTS},
            },
        )
        for relative in TARGET_OWNED_MANIFESTS:
            self.assertEqual(files[relative], {"path": relative, "classification": svs.TARGET_OWNED})
        self.assertEqual(files["LICENSE.txt"]["classification"], svs.BYTE_COPY)
        transform = files["skills/wear-compose-m3/SKILL.md"]
        self.assertEqual(transform["classification"], svs.TRANSFORM)
        self.assertEqual(transform["transform"], svs.VENDOR_SKILL_TRANSFORM_NAME)
        self.assertEqual(transform["transform_version"], svs.VENDOR_SKILL_TRANSFORM_VERSION)
        self.assertEqual(
            transform["source_sha256"], check_repo.sha256_bytes(WEAR_SKILL_SOURCE.encode("utf-8"))
        )
        self.assertEqual(transform["sha256"], check_repo.sha256_bytes(skill.encode("utf-8")))
        self.assertEqual(
            manifest["removed_from_source"],
            [
                {
                    "source_path": "wear/wear-compose-m3/scripts/helper.js",
                    "reason": "Upstream JavaScript is not carried.",
                }
            ],
        )
        self.assertNotIn('"./', (self.package / "PROVENANCE.json").read_text(encoding="utf-8"))

        # The repository gate accepts the manifest, closed over the whole tree.
        self.assertEqual(check_repo.check_provenance_manifests(self.target), [])

        # A second run changes nothing, and check mode agrees.
        before = tree_snapshot(self.package)
        self.assertEqual(self.synchronize()[0], [])
        self.assertEqual(tree_snapshot(self.package), before)
        self.assertEqual(self.synchronize(check_only=True)[0], [])

    def test_an_upstream_path_outside_every_prefix_never_breaks_the_sync(self) -> None:
        self.synchronize()
        before = tree_snapshot(self.package)
        self.commit = commit_files(
            self.source,
            {"wear/new-skill/SKILL.md": "---\nname: new-skill\n---\n", "CONTRIBUTING.md": "x\n"},
            "upstream adds an unrelated skill",
        )
        written, _ = self.synchronize()
        # Only the pin moved: no file from the new skill arrived.
        self.assertEqual(written, ["PROVENANCE.json"])
        after = tree_snapshot(self.package)
        self.assertEqual(
            {path for path in after if after[path] != before.get(path)}, {"PROVENANCE.json"}
        )

    def test_a_new_upstream_path_inside_a_prefix_still_needs_a_custody_assignment(self) -> None:
        self.commit = commit_files(
            self.source,
            {"wear/wear-compose-m3/references/new.md": "# New\n"},
            "upstream adds a file inside the mapped skill",
        )
        with self.assertRaises(svs.SyncError) as caught:
            self.synchronize()
        message = str(caught.exception)
        self.assertIn("no custody assignment", message)
        self.assertIn("wear/wear-compose-m3/references/new.md", message)
        self.assertNotIn("./wear", message)

    def test_a_prefix_the_pinned_commit_does_not_contain_is_refused(self) -> None:
        source = dict(AGENT_SKILLS_SOURCE)
        source["included_prefixes"] = {
            **AGENT_SKILLS_SOURCE["included_prefixes"],  # type: ignore[dict-item]
            "wear/renamed-upstream": "skills/renamed",
        }
        self.config = vendor_config(self.target, source=source, custody=AGENT_SKILLS_CUSTODY)
        with self.assertRaises(svs.SyncError) as caught:
            self.synchronize()
        self.assertIn("wear/renamed-upstream", str(caught.exception))

    def test_a_custody_path_outside_every_prefix_is_refused(self) -> None:
        custody = dict(AGENT_SKILLS_CUSTODY)
        custody["byte_copies"] = [*AGENT_SKILLS_CUSTODY["byte_copies"], "README.md"]
        self.config = vendor_config(self.target, source=AGENT_SKILLS_SOURCE, custody=custody)
        with self.assertRaises(svs.SyncError) as caught:
            self.synchronize()
        self.assertIn("outside every source.included_prefixes entry", str(caught.exception))

    def test_an_explicit_only_skill_is_marked_once_the_descriptor_lists_it(self) -> None:
        """The two-step first synchronization a new derived package goes through.

        The descriptor validator accepts `explicit_only_skills` only for skill
        directories the package already carries, so the first run happens
        without the list. The second run, with it, rewrites the frontmatter, and
        the tree then passes the repository's own skill gate.
        """
        self.synchronize()
        descriptor = self.target / port_config.CONFIG_DIRECTORY_NAME / f"{VENDOR_PACKAGE}.json"
        write(
            descriptor,
            json.dumps(
                vendor_document(
                    source=AGENT_SKILLS_SOURCE,
                    custody=AGENT_SKILLS_CUSTODY,
                    installation={
                        "tiers": ["full"],
                        "scope": "repo",
                        "target_repos": ["example-org/example-repo"],
                        "explicit_only_skills": ["wear-compose-m3"],
                    },
                )
            ),
        )
        # Before the second run the gate reports the disagreement.
        self.assertTrue(
            any(
                "disagrees with explicit_only_skills" in error
                for error in check_repo.check_skill_frontmatter(self.target)
            )
        )
        self.config = port_config.load(VENDOR_PACKAGE, self.target)
        written, _ = self.synchronize()
        self.assertEqual(written, ["PROVENANCE.json", "skills/wear-compose-m3/SKILL.md"])
        skill = (self.package / "skills/wear-compose-m3/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("\ndisable-model-invocation: true\n---\n", skill)
        self.assertEqual(check_repo.check_skill_frontmatter(self.target), [])
        self.assertEqual(check_repo.check_provenance_manifests(self.target), [])
        self.assertEqual(self.synchronize(check_only=True)[0], [])

    def test_two_upstream_paths_landing_on_one_portable_path_are_refused(self) -> None:
        config = vendor_config(
            self.target,
            source={
                "pinned_version": "1.0.0",
                "client_extension_dir": "com.example.client",
                "included_prefixes": {"wear/wear-compose-m3": "com.example.client/wear"},
            },
            custody={
                "byte_copies": ["wear/wear-compose-m3/com.example.client/a.md"],
                "client_byte_copies": ["wear/com.example.client/a.md"],
            },
        )
        files = [
            "wear/wear-compose-m3/com.example.client/a.md",
            "wear/com.example.client/a.md",
        ]
        with unittest.mock.patch.object(svs, "source_package_files", return_value=files):
            with unittest.mock.patch.object(svs, "read_source_file", return_value=b"x"):
                with self.assertRaises(svs.SyncError) as caught:
                    svs.plan_sync(config, self.source, self.commit)
        self.assertIn("land on the portable path", str(caught.exception))

    def package_bytes(self) -> dict[str, bytes]:
        return {
            path.relative_to(self.package).as_posix(): path.read_bytes()
            for path in sorted(self.package.rglob("*"))
            if path.is_file()
        }

    def test_an_upstream_file_mapped_onto_a_package_owned_manifest_is_refused(self) -> None:
        """A mapped upstream file must never replace a manifest this repository authors."""
        before = self.package_bytes()
        self.assertEqual(sorted(before), sorted(TARGET_OWNED_MANIFESTS))
        for target, owner in (
            ("plugin.json", "the portable Agent Plugins manifest"),
            (".claude-plugin/plugin.json", "the Claude packaging manifest"),
            (".codex-plugin/plugin.json", "the Codex packaging manifest"),
            ("PROVENANCE.json", "the manifest this synchronization generates"),
            # One file with plugin.json on a filesystem that ignores case.
            ("Plugin.JSON", "the portable Agent Plugins manifest"),
        ):
            with self.subTest(target=target):
                config = vendor_config(
                    self.target,
                    source={"pinned_version": "1.0.0", "included_prefixes": {"LICENSE.txt": target}},
                    custody={"byte_copies": ["LICENSE.txt"]},
                )
                with self.assertRaises(svs.SyncError) as caught:
                    svs.synchronize(config, self.source, self.commit, root=self.target)
                message = str(caught.exception)
                self.assertIn(f"LICENSE.txt would be written over {target}, {owner}", message)
                self.assertEqual(self.package_bytes(), before)

    def test_a_mapped_directory_cannot_reach_a_package_owned_manifest_either(self) -> None:
        commit = commit_files(self.source, {"meta/plugin.json": "{}\n"}, "add a manifest")
        for directory in (".claude-plugin", ".codex-plugin"):
            with self.subTest(directory=directory):
                config = vendor_config(
                    self.target,
                    source={"pinned_version": "1.0.0", "included_prefixes": {"meta": directory}},
                    custody={"byte_copies": ["meta/plugin.json"]},
                )
                before = self.package_bytes()
                with self.assertRaises(svs.SyncError) as caught:
                    svs.synchronize(config, self.source, commit, root=self.target)
                self.assertIn(
                    f"meta/plugin.json would be written over {directory}/plugin.json",
                    str(caught.exception),
                )
                self.assertEqual(self.package_bytes(), before)

    def test_an_upstream_manifest_is_superseded_not_copied(self) -> None:
        """An upstream root `plugin.json` kept at its own path meets the package's own."""
        commit = commit_files(self.source, {"plugin.json": '{"name": "upstream"}\n'}, "manifest")
        source = {
            "pinned_version": "1.0.0",
            "included_prefixes": {"plugin.json": "plugin.json", "LICENSE.txt": "LICENSE.txt"},
        }
        copied = vendor_config(
            self.target, source=source, custody={"byte_copies": ["LICENSE.txt", "plugin.json"]}
        )
        with self.assertRaises(svs.SyncError) as caught:
            svs.synchronize(copied, self.source, commit, root=self.target)
        self.assertIn("superseded_by_target_owned", str(caught.exception))

        superseded = vendor_config(
            self.target,
            source=source,
            custody={"byte_copies": ["LICENSE.txt"], "superseded_by_target_owned": ["plugin.json"]},
        )
        svs.synchronize(superseded, self.source, commit, root=self.target)
        self.assertEqual(
            (self.package / "plugin.json").read_text(encoding="utf-8"),
            TARGET_OWNED_MANIFESTS["plugin.json"],
        )
        entries = {entry["path"]: entry for entry in self.manifest()["files"]}  # type: ignore[union-attr]
        self.assertEqual(entries["plugin.json"]["classification"], "target-owned")


class SourceVersionTests(unittest.TestCase):
    """Where the recorded upstream version comes from, and that it is never invented."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.base = Path(self._temporary.name)
        self.target = self.base / "target"

    def version(self, files: dict[str, str], **source: object) -> str:
        checkout = self.base / f"upstream-{len(list(self.base.iterdir()))}"
        commit = commit_files(checkout, files)
        config = vendor_config(self.target, source=source)
        return svs.source_version(config, checkout, commit)

    def test_a_bare_upstream_records_its_pinned_version(self) -> None:
        self.assertEqual(self.version({"SKILL.md": "x\n"}, pinned_version="0.7.0"), "0.7.0")
        # Named directly even when the upstream happens to carry a plugin.json.
        self.assertEqual(
            self.version(
                {"plugin.json": json.dumps({"version": "9.9.9"})}, pinned_version="0.7.0"
            ),
            "0.7.0",
        )

    def test_with_no_manifest_and_no_pinned_version_the_sync_stops(self) -> None:
        with self.assertRaises(svs.SyncError) as caught:
            self.version({"SKILL.md": "x\n"})
        message = str(caught.exception)
        self.assertIn("source.pinned_version", message)
        self.assertIn("plugin.json is not in", message)
        self.assertNotIn("./plugin.json", message)

    def test_an_upstream_manifest_is_read_when_one_exists(self) -> None:
        manifest = json.dumps({"name": "x", "version": "3.1.4"})
        # A nested package path in the agent-skills layout, with no pin stated.
        self.assertEqual(
            self.version({"pkg/plugin.json": manifest}, package_path="pkg"), "3.1.4"
        )
        # The default layout reads the manifest first and keeps the pin as the
        # fallback for a file the commit does not hold or that states no version.
        claude = {"layout": port_config.CLAUDE_PLUGIN_LAYOUT, "package_path": "pkg"}
        self.assertEqual(
            self.version({"pkg/plugin.json": manifest}, pinned_version="0.7.0", **claude), "3.1.4"
        )
        self.assertEqual(
            self.version({"pkg/SKILL.md": "x\n"}, pinned_version="0.7.0", **claude), "0.7.0"
        )
        self.assertEqual(
            self.version({"pkg/plugin.json": "{}"}, pinned_version="0.7.0", **claude), "0.7.0"
        )
        with self.assertRaises(svs.SyncError) as caught:
            self.version({"pkg/plugin.json": "{}"}, **claude)
        self.assertIn("has no non-empty version", str(caught.exception))
        with self.assertRaises(svs.SyncError) as caught:
            self.version({"pkg/plugin.json": "not json"}, **claude)
        self.assertIn("is not readable JSON", str(caught.exception))

if __name__ == "__main__":
    unittest.main()
