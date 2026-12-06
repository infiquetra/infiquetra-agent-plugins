"""Vendor commit pins, the license and pin-parity gate, the skill radar, and their workflows.

Everything here is offline and standard library only. The radar is driven from
saved tree payloads or a stand-in opener, never the network, and the two
command-line tools are also run the way a maintainer runs them.
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
RADAR_SCRIPT = ROOT / "scripts" / "vendor_org_radar.py"
CHECKER_SCRIPT = ROOT / "scripts" / "ci" / "check_vendor_license_isolation.py"
WORKFLOWS = ROOT / ".github" / "workflows"
CI_WORKFLOW = WORKFLOWS / "ci.yml"
SCAN_WORKFLOW = WORKFLOWS / "vendor-security-scan.yml"
RADAR_WORKFLOW = WORKFLOWS / "vendor-radar.yml"
RENOVATE_CONFIG = ROOT / "renovate.json"
VENDOR_PINS = ROOT / "schemas" / "vendor-pins.json"
ALLOWLIST = ROOT / "schemas" / "allowlisted-vendor-orgs.json"
BASELINE = ROOT / "schemas" / "vendor-radar-baseline.json"

APPROVED_ORGANIZATIONS = (
    "GoogleChrome", "google-gemini", "android", "flutter", "vercel-labs", "aws", "cloudflare",
    "stripe", "trailofbits", "huggingface", "NVIDIA", "microsoft", "anthropics", "openai",
    "google-deepmind", "grafana",
)
OLD_COMMIT = "1" * 40
NEW_COMMIT = "2" * 40
PINNED_ACTION = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RADAR = _load("vendor_org_radar_under_test", RADAR_SCRIPT)
CHECKER = _load("vendor_license_isolation_under_test", CHECKER_SCRIPT)


def write_json(path: Path, document: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def run_script(script: Path, *arguments: object, env: dict[str, str] | None = None):
    return subprocess.run(
        [sys.executable, str(script), *map(str, arguments)],
        capture_output=True, text=True, timeout=60, env=env, check=False,
    )


def environment_without_token() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key != "GITHUB_TOKEN"}


def tree(*paths: str, extra: list[dict[str, object]] | None = None) -> dict[str, object]:
    entries: list[dict[str, object]] = [
        {"path": path, "mode": "100644", "type": "blob", "sha": "0" * 40} for path in paths
    ]
    return {"sha": "0" * 40, "tree": entries + (extra or []), "truncated": False}


def allowlist(*organizations: tuple[str, list[str]]) -> dict[str, object]:
    return {
        "schema_version": "1",
        "organizations": [
            {
                "organization": organization,
                "repositories": [{"repository": name, "branch": "main"} for name in repositories],
            }
            for organization, repositories in organizations
        ],
    }


def pin(package: str, repository: str, commit: str) -> dict[str, str]:
    return {
        "package": package, "repository": repository, "branch": "main",
        "commit": commit, "license": "Apache-2.0",
    }


def pins_document(*entries: dict[str, str]) -> dict[str, object]:
    return {"schema_version": "1", "packages": {entry["package"]: entry for entry in entries}}


class RenovateConfigTests(unittest.TestCase):
    def test_renovate_config_custom_manager_matches_vendor_pins_40_char_shas(self):
        config = json.loads(RENOVATE_CONFIG.read_text(encoding="utf-8"))
        self.assertEqual(config["$schema"], "https://docs.renovatebot.com/renovate-schema.json")
        self.assertEqual(config["timezone"], "America/Indiana/Indianapolis")
        self.assertEqual(config["schedule"], ["before 9am on monday"])
        self.assertIs(config["automerge"], False)
        # Nothing but the vendor pin manager runs, so adopting Renovate cannot
        # start proposing unrelated dependency updates.
        self.assertEqual(config["enabledManagers"], ["custom.regex"])

        (manager,) = config["customManagers"]
        self.assertEqual(manager["customType"], "regex")
        self.assertEqual(manager["datasourceTemplate"], "git-refs")
        self.assertEqual(manager["packageNameTemplate"], "https://github.com/{{{depName}}}")

        (file_pattern,) = manager["managerFilePatterns"]
        self.assertTrue(file_pattern.startswith("/") and file_pattern.endswith("/"))
        file_expression = re.compile(file_pattern[1:-1])
        self.assertTrue(file_expression.search("schemas/vendor-pins.json"))
        for other in ("ports/vendor-pins.json", "schemas/vendor-pins.json.bak",
                      "nested/schemas/vendor-pins.json", "schemas/vendor-radar-baseline.json"):
            self.assertIsNone(file_expression.search(other), other)

        # Renovate writes named groups as (?<name>...); Python spells them (?P<name>...).
        (match_string,) = manager["matchStrings"]
        self.assertNotIn("(?<=", match_string)
        self.assertNotIn("(?<!", match_string)
        expression = re.compile(match_string.replace("(?<", "(?P<"))
        self.assertEqual(
            set(expression.groupindex), {"depName", "currentValue", "currentDigest"}
        )

        first = pin("vendor-android", "android/skills", "0123456789abcdef0123456789abcdef01234567")
        second = pin(
            "vendor-hf-ml", "huggingface/skills", "b76dfd959d2b2efdd4ccd385df702a962b659cf2"
        )
        second["branch"] = "release/1.x"
        document = pins_document(first, second)
        for label, text in (
            ("indented", json.dumps(document, indent=2)),
            ("compact", json.dumps(document, separators=(",", ":"))),
        ):
            with self.subTest(serialization=label):
                found = [match.groupdict() for match in expression.finditer(text)]
                self.assertEqual(
                    found,
                    [
                        {"depName": entry["repository"], "currentValue": entry["branch"],
                         "currentDigest": entry["commit"]}
                        for entry in (first, second)
                    ],
                )
                for match in found:
                    self.assertEqual(len(match["currentDigest"]), 40)

        for label, broken in (
            ("39 characters", pin("vendor-x", "owner/name", "a" * 39)),
            ("41 characters", pin("vendor-x", "owner/name", "a" * 41)),
            ("uppercase", pin("vendor-x", "owner/name", "A" * 40)),
            ("not hexadecimal", pin("vendor-x", "owner/name", "g" * 40)),
            ("full URL instead of a slug", pin("vendor-x", "https://github.com/o/n", "a" * 40)),
        ):
            with self.subTest(rejected=label):
                self.assertIsNone(expression.search(json.dumps(pins_document(broken), indent=2)))
        reordered = {"package": "vendor-x", "commit": "a" * 40, "branch": "main",
                     "repository": "owner/name", "license": "MIT"}
        self.assertIsNone(expression.search(json.dumps({"packages": {"vendor-x": reordered}})))

        # The real file: every recorded pin is one Renovate can see. It starts
        # empty, and its own description must not look like a pin.
        real_text = VENDOR_PINS.read_text(encoding="utf-8")
        real = json.loads(real_text)
        self.assertEqual(real["schema_version"], "1")
        self.assertEqual(tuple(real["entry_field_order"]), CHECKER.PIN_FIELDS)
        self.assertEqual(len(expression.findall(real_text)), len(real["packages"]))

        (rule,) = config["packageRules"]
        self.assertEqual(rule["matchManagers"], ["custom.regex"])
        self.assertEqual(rule["matchDatasources"], ["git-refs"])
        self.assertEqual(rule["groupName"], "vendor-skills")
        self.assertIs(rule["automerge"], False)
        notes = " ".join(rule["prBodyNotes"])
        for required in ("scripts/sync_vendor_source.py", "PROVENANCE.json",
                         "vendor-security-scan.yml"):
            self.assertIn(required, notes)
        self.assertNotIn('"automerge": true', RENOVATE_CONFIG.read_text(encoding="utf-8"))


class VendorOrgRadarTests(unittest.TestCase):
    def test_vendor_org_radar_detects_new_skill_paths_and_ignores_known_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            fixtures = work / "fixtures"
            write_json(work / "allowlist.json", allowlist(
                ("example-org", ["example-org/skills", "example-org/quiet"]),
                ("Second-Org", ["Second-Org/agent-pack"]),
            ))
            write_json(work / "baseline.json", {
                "schema_version": "1",
                "repositories": {
                    "example-org/skills": ["skills/known/SKILL.md"],
                    "example-org/quiet": ["only/SKILL.md"],
                },
            })
            write_json(fixtures / "example-org__skills.json", tree(
                "skills/known/SKILL.md",
                "skills/fresh/SKILL.md",
                "SKILL.md",
                "skills/fresh/README.md",
                "skills/lowercase/skill.md",
                "skills/prefix/MYSKILL.md",
                "skills/suffix/SKILL.md.bak",
                extra=[{"path": "skills/directory/SKILL.md", "type": "tree", "sha": "0" * 40}],
            ))
            write_json(fixtures / "example-org__quiet.json", tree("only/SKILL.md", "README.md"))
            write_json(fixtures / "Second-Org__agent-pack.json", tree("a/SKILL.md", "b/SKILL.md"))

            def radar(baseline: Path):
                return run_script(
                    RADAR_SCRIPT, "--allowlist", work / "allowlist.json", "--baseline", baseline,
                    "--fixtures", fixtures, "--out", work / "out" / "report.md",
                    "--summary-json", work / "out" / "summary.json",
                    env=environment_without_token(),
                )

            result = radar(work / "baseline.json")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                json.loads((work / "out" / "summary.json").read_text(encoding="utf-8")),
                {"has_new": True, "new_count": 4, "repos_checked": 3, "repos_failed": 0,
                 "repos_truncated": 0},
            )
            report = (work / "out" / "report.md").read_text(encoding="utf-8")
            listed = re.findall(r"^- `([^`]+)`$", report, re.MULTILINE)
            self.assertEqual(
                listed, ["SKILL.md", "skills/fresh/SKILL.md", "a/SKILL.md", "b/SKILL.md"]
            )
            self.assertIn("### example-org/skills (branch `main`): 2 new", report)
            self.assertIn("### Second-Org/agent-pack (branch `main`): 2 new", report)
            self.assertIn("- example-org/quiet: 1 known skill path(s)", report)
            self.assertNotIn("skills/known/SKILL.md", report)

            # Once the reviewed paths are recorded, the same upstream state is quiet.
            write_json(work / "caught-up.json", {
                "schema_version": "1",
                "repositories": {
                    "example-org/skills": ["skills/known/SKILL.md", "skills/fresh/SKILL.md",
                                           "SKILL.md"],
                    "example-org/quiet": ["only/SKILL.md"],
                    "second-org/agent-pack": ["a/SKILL.md", "b/SKILL.md"],
                },
            })
            result = radar(work / "caught-up.json")
            self.assertEqual(result.returncode, 0, result.stderr)
            summary = json.loads((work / "out" / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual((summary["has_new"], summary["new_count"]), (False, 0))

            # A repository with no saved payload is a failed read, not "nothing new".
            (fixtures / "example-org__quiet.json").unlink()
            result = radar(work / "caught-up.json")
            self.assertEqual(result.returncode, 1)
            summary = json.loads((work / "out" / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual((summary["repos_checked"], summary["repos_failed"]), (2, 1))
            self.assertIn("example-org/quiet: not read", (work / "out" / "report.md").read_text())

        usage = run_script(RADAR_SCRIPT, "--help")
        self.assertEqual(usage.returncode, 0, usage.stderr)
        for flag in ("--allowlist", "--baseline", "--fixtures", "--out", "--summary-json"):
            self.assertIn(flag, usage.stdout)

    def test_allowlist_names_the_sixteen_approved_organizations_and_baseline_covers_them(self):
        document = json.loads(ALLOWLIST.read_text(encoding="utf-8"))
        self.assertEqual(
            [entry["organization"] for entry in document["organizations"]],
            list(APPROVED_ORGANIZATIONS),
        )
        watched = RADAR.load_allowlist(ALLOWLIST)
        self.assertEqual({name.split("/")[0] for name, _ in watched}, set(APPROVED_ORGANIZATIONS))
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
        self.assertEqual(baseline["schema_version"], "1")
        self.assertEqual(list(baseline["repositories"]), [name for name, _ in watched])
        for repository, paths in baseline["repositories"].items():
            with self.subTest(repository=repository):
                self.assertTrue(paths)
                self.assertEqual(paths, sorted(set(paths)))
                self.assertTrue(all(path.rsplit("/", 1)[-1] == "SKILL.md" for path in paths))

    def test_vendor_org_radar_strips_credentials_and_never_executes_untrusted_content(self):
        # Assembled at run time so no credential-shaped literal sits in the repository.
        token = "ghp_" + "A1b2" * 9
        password = "hunter" + "2" * 6
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            marker = work / "executed"
            hostile = tree(
                f"skills/{token}/SKILL.md",
                f"docs/https://bot:{password}@example.invalid/SKILL.md",
                "skills/`touch " + str(marker) + "`/SKILL.md",
                "skills/line\nbreak/SKILL.md",
                "skills/$(touch " + str(marker) + ")/SKILL.md",
            )
            hostile["tree"].append({
                "path": "skills/payload/SKILL.md", "type": "blob",
                "content": f"__import__('pathlib').Path({str(marker)!r}).write_text('ran')",
                "url": f"https://api.github.com/repos/o/r/git/blobs/x?access_token={token}",
            })
            write_json(work / "allowlist.json", allowlist(
                ("example-org", ["example-org/skills", "example-org/limited"]),
            ))
            write_json(work / "baseline.json", {"schema_version": "1", "repositories": {}})
            requests: list[urllib.request.Request] = []

            class Response:
                def __init__(self, payload: bytes):
                    self.payload = payload

                def __enter__(self):
                    return self

                def __exit__(self, *exc_info):
                    return False

                def read(self, limit: int = -1) -> bytes:
                    return self.payload

            def opener(request, timeout):
                requests.append(request)
                if "/example-org/limited/" in request.full_url:
                    raise urllib.error.HTTPError(
                        f"{request.full_url}&access_token={token}", 403,
                        f"rate limit exceeded for Bearer {token}", None, None,
                    )
                return Response(json.dumps(hostile).encode("utf-8"))

            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": token}), \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                status = RADAR.main(
                    ["--allowlist", str(work / "allowlist.json"),
                     "--baseline", str(work / "baseline.json"),
                     "--out", str(work / "report.md"),
                     "--summary-json", str(work / "summary.json")],
                    opener=opener,
                )

            # One repository answered, one failed: a failed read is never silent.
            self.assertEqual(status, 1)
            report = (work / "report.md").read_text(encoding="utf-8")
            summary_text = (work / "summary.json").read_text(encoding="utf-8")
            self.assertEqual(json.loads(summary_text)["repos_failed"], 1)
            self.assertEqual(json.loads(summary_text)["new_count"], 6)

            # The credential reaches GitHub in a header and appears nowhere else.
            for label, text in (("report", report), ("summary", summary_text),
                                ("stdout", stdout.getvalue()), ("stderr", stderr.getvalue())):
                with self.subTest(output=label):
                    self.assertNotIn(token, text)
                    self.assertNotIn(password, text)
            self.assertIn("- `skills/[REDACTED]/SKILL.md`", report)
            self.assertIn("- `docs/https://[REDACTED]@example.invalid/SKILL.md`", report)
            self.assertIn("example-org/limited: not read.", report)
            self.assertIn("[REDACTED]", stderr.getvalue())

            # Untrusted names stay inert: no control character or backtick
            # escapes its code span, and nothing they describe was run.
            for line in report.splitlines():
                if line.startswith("- `"):
                    self.assertEqual(line.count("`"), 2, line)
            self.assertIn("- `skills/line?break/SKILL.md`", report)
            self.assertFalse(marker.exists())

            # Only read-only Git Trees listings on the GitHub API were requested.
            self.assertEqual(len(requests), 2)
            for request in requests:
                self.assertEqual(request.get_method(), "GET")
                self.assertIsNone(request.data)
                self.assertRegex(
                    request.full_url,
                    r"\Ahttps://api\.github\.com/repos/example-org/[a-z]+/git/trees/main"
                    r"\?recursive=1\Z",
                )
                self.assertEqual(request.get_header("Authorization"), f"Bearer {token}")

        self.assertEqual(
            RADAR.redact(f"key {token} and AKIA" + "Q" * 16), "key [REDACTED] and [REDACTED]"
        )
        self.assertEqual(
            RADAR.redact("Authorization: Bearer " + "z9" * 12), "Authorization: [REDACTED]"
        )

        # The script has no way to run what it reads: no evaluation, no process
        # spawning, no dynamic import, and no request for a file's content.
        source = RADAR_SCRIPT.read_text(encoding="utf-8")
        module = ast.parse(source)
        imported, builtins_called, methods_called = set(), set(), set()
        for node in ast.walk(module):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                builtins_called.add(node.func.id)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                methods_called.add(node.func.attr)
        self.assertFalse(
            imported & {"subprocess", "importlib", "runpy", "pickle", "marshal", "shelve", "code",
                        "ctypes", "multiprocessing"},
        )
        self.assertFalse(builtins_called & {"eval", "exec", "compile", "__import__"})
        self.assertFalse(methods_called & {"system", "popen", "spawn", "exec_module"})
        for endpoint in ("/git/blobs", "/contents/", "raw.githubusercontent.com"):
            self.assertNotIn(endpoint, source)

        # A redirect may not carry the Authorization header off the API host.
        handler = RADAR._SameHostRedirects()
        request = urllib.request.Request(RADAR.tree_url("example-org/skills", "main"))
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(request, None, 302, "Found", {}, "https://example.invalid/x")
        followed = handler.redirect_request(
            request, None, 301, "Moved", {}, "https://api.github.com/repositories/1/git/trees/main"
        )
        self.assertIsNotNone(followed)

        # The allowlist is the boundary: a repository outside its organization,
        # or a name that could reshape the request URL, stops the run.
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            write_json(work / "baseline.json", {"schema_version": "1", "repositories": {}})
            for label, repository in (
                ("another owner", "someone-else/skills"),
                ("path traversal", "example-org/.."),
                ("query injection", "example-org/skills?ref=x"),
                ("extra segment", "example-org/skills/extra"),
            ):
                with self.subTest(refused=label):
                    write_json(work / "allowlist.json", allowlist(("example-org", [repository])))
                    with self.assertRaises(RADAR.RadarError):
                        RADAR.load_allowlist(work / "allowlist.json")
                    refused = run_script(
                        RADAR_SCRIPT, "--allowlist", work / "allowlist.json",
                        "--baseline", work / "baseline.json", "--fixtures", work,
                        env=environment_without_token(),
                    )
                    self.assertEqual(refused.returncode, 2, refused.stderr)


class VendorLicenseAndPinParityTests(unittest.TestCase):
    def check(self, root: Path):
        return run_script(CHECKER_SCRIPT, "--root", root)

    def test_license_isolation_rejects_cc_by_sa_outside_vendor_trailofbits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_json(root / "schemas" / "vendor-pins.json", pins_document())
            isolated = root / "plugins" / "vendor-trailofbits"
            (isolated / "skills" / "sharp-edges").mkdir(parents=True)
            (isolated / "LICENSE").write_text("License: CC-BY-SA-4.0\n", encoding="utf-8")
            (isolated / "skills" / "sharp-edges" / "SKILL.md").write_text(
                "---\nlicense: CC-BY-SA-4.0\n---\n", encoding="utf-8"
            )
            (root / "plugins" / "reviews").mkdir()
            (root / "plugins" / "reviews" / "README.md").write_text(
                "Apache-2.0\n", encoding="utf-8"
            )
            clean = self.check(root)
            self.assertEqual(clean.returncode, 0, clean.stderr)

            cases = (
                ("versioned identifier", "plugins/reviews/NOTICE",
                 b"one\ntwo\nSPDX: CC-BY-SA-4.0\n",
                 "plugins/reviews/NOTICE: line 3"),
                ("bare lowercase marker", "plugins/vendor-stripe/skills/a/SKILL.md",
                 b"licensed cc-by-sa\n", "plugins/vendor-stripe/skills/a/SKILL.md: line 1"),
                ("sibling directory sharing the prefix",
                 "plugins/vendor-trailofbits-extra/README.md",
                 b"CC-BY-SA\n", "plugins/vendor-trailofbits-extra/README.md: line 1"),
                ("not UTF-8 text", "plugins/reviews/blob.bin", b"\xff\xfe\x00Cc-By-Sa-4.0\x00",
                 "plugins/reviews/blob.bin: line 1"),
            )
            for label, relative, payload, expected in cases:
                with self.subTest(marker=label):
                    offender = root / relative
                    offender.parent.mkdir(parents=True, exist_ok=True)
                    offender.write_bytes(payload)
                    try:
                        refused = self.check(root)
                        self.assertEqual(refused.returncode, 1, refused.stdout)
                        self.assertIn(expected, refused.stderr)
                        self.assertIn("outside plugins/vendor-trailofbits/", refused.stderr)
                        self.assertNotIn("plugins/vendor-trailofbits/LICENSE", refused.stderr)
                    finally:
                        offender.unlink()
            self.assertEqual(self.check(root).returncode, 0)

        # This repository today: no vendor packages yet, an empty pin file, a clean pass.
        real = run_script(CHECKER_SCRIPT)
        self.assertEqual(real.returncode, 0, real.stderr)
        self.assertIn("OK", real.stdout)

    def test_vendor_pins_parity_rejects_pin_ahead_of_provenance_and_passes_when_synced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pins_path = root / "schemas" / "vendor-pins.json"
            descriptor = root / "ports" / "vendor-demo.json"
            provenance = root / "plugins" / "vendor-demo" / "PROVENANCE.json"
            upstream = "https://github.com/Example-Org/skills"

            def synchronize(commit: str) -> None:
                write_json(provenance, {
                    "source_repository": upstream, "source_commit": commit, "files": [],
                })

            write_json(descriptor, {
                "schema_version": "5", "package": "vendor-demo",
                "package_root": "plugins/vendor-demo",
                "source": {"repository": upstream, "package_path": "."},
                "custody": {},
            })
            # An authored package that merely shares the prefix has no upstream to pin.
            write_json(root / "ports" / "vendor-authored.json", {
                "schema_version": "5", "package": "vendor-authored",
                "package_root": "plugins/vendor-authored",
            })
            (root / "plugins" / "vendor-authored").mkdir(parents=True)
            synchronize(OLD_COMMIT)
            write_json(
                pins_path, pins_document(pin("vendor-demo", "example-org/skills", OLD_COMMIT))
            )
            agreed = self.check(root)
            self.assertEqual(agreed.returncode, 0, agreed.stderr)
            self.assertIn("1 derived vendor package(s), 1 pin(s)", agreed.stdout)

            # What a Renovate pull request does: advance the pin and nothing else.
            write_json(
                pins_path, pins_document(pin("vendor-demo", "example-org/skills", NEW_COMMIT))
            )
            ahead = self.check(root)
            self.assertEqual(ahead.returncode, 1, ahead.stdout)
            self.assertIn("vendor-demo: pin commit", ahead.stderr)
            self.assertIn(NEW_COMMIT, ahead.stderr)
            self.assertIn(OLD_COMMIT, ahead.stderr)
            self.assertIn("scripts/sync_vendor_source.py", ahead.stderr)

            # Resynchronizing the package to the pinned commit is what clears it.
            synchronize(NEW_COMMIT)
            synced = self.check(root)
            self.assertEqual(synced.returncode, 0, synced.stderr)

            good = pin("vendor-demo", "example-org/skills", NEW_COMMIT)
            reordered = {key: good[key] for key in ("package", "commit", "branch", "repository",
                                                    "license")}
            extra_field = {**good, "notes": "unexpected"}
            other = pin("vendor-other", "example-org/other", NEW_COMMIT)
            cases = (
                ("derived package without a pin", pins_document(), "has no entry in"),
                ("pin without a derived package", pins_document(good, other),
                 "vendor-other: pinned in"),
                ("pin for an authored package",
                 pins_document(good, pin("vendor-authored", "example-org/a", NEW_COMMIT)),
                 "vendor-authored: pinned in"),
                ("different repository",
                 pins_document(pin("vendor-demo", "example-org/elsewhere", NEW_COMMIT)),
                 "does not match ports/vendor-demo.json source.repository"),
                ("uppercase commit",
                 pins_document(pin("vendor-demo", "example-org/skills", "A" * 40)),
                 "40-character lowercase hexadecimal commit"),
                ("short commit", pins_document(pin("vendor-demo", "example-org/skills", "a" * 39)),
                 "40-character lowercase hexadecimal commit"),
                ("fields out of order",
                 {"schema_version": "1", "packages": {"vendor-demo": reordered}},
                 "in that order"),
                ("unknown field", {"schema_version": "1", "packages": {"vendor-demo": extra_field}},
                 "in that order"),
                ("key differs from package",
                 {"schema_version": "1", "packages": {"vendor-x": good}},
                 "packages.vendor-x.package must equal its key"),
                ("wrong schema version", {**pins_document(good), "schema_version": "2"},
                 'schema_version must be "1"'),
            )
            for label, document, expected in cases:
                with self.subTest(disagreement=label):
                    write_json(pins_path, document)
                    refused = self.check(root)
                    self.assertEqual(refused.returncode, 1, refused.stdout)
                    self.assertIn(expected, refused.stderr)

            write_json(pins_path, pins_document(good))
            self.assertEqual(self.check(root).returncode, 0)

            # The package tree is the third party to the agreement.
            provenance.unlink()
            missing = self.check(root)
            self.assertEqual(missing.returncode, 1)
            self.assertIn("plugins/vendor-demo/PROVENANCE.json is missing", missing.stderr)
            synchronize(NEW_COMMIT)
            write_json(root / "plugins" / "vendor-stray" / "PROVENANCE.json", {
                "source_repository": upstream, "source_commit": NEW_COMMIT,
            })
            stray = self.check(root)
            self.assertEqual(stray.returncode, 1)
            self.assertIn("vendor-stray: plugins/vendor-stray/PROVENANCE.json exists", stray.stderr)

            pins_path.unlink()
            absent = self.check(root)
            self.assertEqual(absent.returncode, 1)
            self.assertIn("missing vendor pin file", absent.stderr)

        # A file that parses to JSON null, or to anything but an object, is the
        # wrong shape. It must not read as "nothing here to check".
        for label, relative in (
            ("pin file", "schemas/vendor-pins.json"),
            ("port descriptor", "ports/vendor-demo.json"),
            ("provenance manifest", "plugins/vendor-demo/PROVENANCE.json"),
        ):
            for payload in ("null", "[]", '"text"'):
                with self.subTest(file=label, payload=payload), \
                        tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    write_json(root / "schemas" / "vendor-pins.json", pins_document())
                    target = root / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(payload + "\n", encoding="utf-8")
                    refused = self.check(root)
                    self.assertEqual(refused.returncode, 1, refused.stdout)
                    self.assertIn(f"{relative}: must be a JSON object", refused.stderr)


def action_references(text: str) -> list[str]:
    return re.findall(r"^\s*(?:-\s+)?uses:\s*(\S+)", text, re.MULTILINE)


def top_level_block(text: str, key: str) -> list[str]:
    """The indented lines directly under a top-level ``key:``."""
    match = re.search(rf"^{re.escape(key)}:\n((?:[ \t]+\S.*\n)+)", text, re.MULTILINE)
    return match.group(1).splitlines() if match else []


def job_blocks(text: str) -> dict[str, str]:
    """Each job's text, keyed by job id, in file order."""
    body = text.split("\njobs:\n", 1)[1]
    starts = list(re.finditer(r"^  ([A-Za-z0-9_-]+):\n", body, re.MULTILINE))
    return {
        match.group(1): body[match.start():(starts[index + 1].start() if index + 1 < len(starts)
                                           else len(body))]
        for index, match in enumerate(starts)
    }


def step_script(text: str, name: str) -> str:
    """The shell script of the named step's ``run: |`` block, with its YAML indentation removed."""
    step = text.split(f"      - name: {name}\n", 1)[1]
    body = step.split("        run: |\n", 1)[1]
    lines = []
    for line in body.splitlines():
        if line.strip() and not line.startswith(" " * 10):
            break
        lines.append(line[10:])
    return "\n".join(lines).rstrip() + "\n"


def write_executable(path: Path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


BASH = shutil.which("bash")

# Stands in for the skill scanner: records how it was called, writes the JSON
# report the test planned for that package, and exits with the planned status.
STUB_SCANNER = """
import json, os, sys
arguments = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(arguments) + "\\n")
if arguments[:1] != ["scan-all"]:
    sys.exit(64)
plan = json.loads(os.environ["STUB_PLAN"]).get(arguments[1].split("/")[1], {})
if "report" in plan:
    with open(arguments[arguments.index("--output-json") + 1], "w", encoding="utf-8") as out:
        json.dump(plan["report"], out)
sys.exit(plan.get("exit", 0))
"""

# Stands in for gh: records how it was called, answers `issue list` with the
# open issues the test planned, and keeps a copy of any body it was handed.
STUB_GH = """
import json, os, shutil, sys
arguments = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(arguments) + "\\n")
if arguments[:2] == ["issue", "list"]:
    sys.stdout.write(os.environ["STUB_ISSUES"])
elif "--body-file" in arguments:
    shutil.copyfile(arguments[arguments.index("--body-file") + 1], os.environ["STUB_BODY"])
"""

# The analyzers scanner 2.3.3 lists for a static and behavioral scan, and the
# two ways it records a semantic pass that failed, as observed from a real run
# against an unreachable provider: an analyzers_failed entry and an INFO finding.
STATIC_ANALYZERS = ["static_analyzer", "bytecode", "pipeline", "correlation", "behavioral_analyzer"]
LLM_FAILURE_ENTRY = {"analyzer": "llm_analyzer", "error": "InternalServerError: Connection error."}
LLM_FAILURE_FINDING = {
    "rule_id": "LLM_ANALYSIS_FAILED", "severity": "INFO", "analyzer": "llm",
    "title": "LLM analysis failed",
}


def scan_report(*skills: dict[str, object]) -> dict[str, object]:
    return {"summary": {"total_skills_scanned": len(skills)}, "results": list(skills)}


def skill_result(name: str, used: list[str], *, failed=(), findings=()) -> dict[str, object]:
    result: dict[str, object] = {
        "skill_name": name, "analyzers_used": used, "findings": list(findings),
    }
    if failed:
        result["analyzers_failed"] = list(failed)
    return result


class VendorWorkflowTests(unittest.TestCase):
    def assert_actions_pinned_like_ci(self, text: str) -> list[str]:
        ci_pins = dict(
            reference.split("@", 1)
            for reference in action_references(CI_WORKFLOW.read_text(encoding="utf-8"))
        )
        references = action_references(text)
        self.assertTrue(references)
        for reference in references:
            with self.subTest(uses=reference):
                self.assertRegex(reference, rf"\A{PINNED_ACTION.pattern}\Z")
                action, commit = reference.split("@", 1)
                if action in ci_pins:
                    self.assertEqual(commit, ci_pins[action])
        return references

    def assert_expressions_stay_out_of_scripts(self, text: str) -> None:
        """A ``${{ }}`` expression may set a YAML value, never sit inside a shell script."""
        for line in text.splitlines():
            if "${{" in line:
                self.assertRegex(line, r"^\s*(?!run:)[A-Za-z_][\w-]*:\s", line)

    def test_security_scan_workflow_pins_scanner_version_uses_behavioral_and_supports_dispatch(self):
        text = SCAN_WORKFLOW.read_text(encoding="utf-8")
        references = self.assert_actions_pinned_like_ci(text)
        self.assertEqual(
            sorted({reference.split("@")[0] for reference in references}),
            ["actions/checkout", "actions/setup-python", "actions/upload-artifact"],
        )
        self.assert_expressions_stay_out_of_scripts(text)

        # Read-only everywhere: the top-level grant is the only one, and nothing writes.
        self.assertEqual(top_level_block(text, "permissions"), ["  contents: read"])
        self.assertEqual(text.count("permissions:"), 1)
        self.assertIsNone(re.search(r":\s*write\b", text))
        self.assertIn("persist-credentials: false", text)

        triggers = "\n".join(top_level_block(text, "on"))
        for trigger in ("  pull_request:", "  push:", "  workflow_dispatch:"):
            self.assertIn(trigger, triggers.splitlines())
        self.assertRegex(triggers, r"push:\n\s+branches:\n\s+- main\n")
        # Every package under plugins/ triggers the run, because the license
        # check applies to first-party packages as much as to vendor ones.
        for watched in ("ports/**", "plugins/**", "schemas/vendor-pins.json",
                        "scripts/ci/check_vendor_license_isolation.py",
                        ".github/workflows/vendor-security-scan.yml"):
            with self.subTest(path=watched):
                self.assertEqual(triggers.count(f"- '{watched}'"), 2)
        self.assertNotIn("plugins/vendor-", triggers)

        self.assertIn("run: python3 scripts/ci/check_vendor_license_isolation.py", text)

        # The scanner is pinned exactly, installed into its own environment,
        # and always runs the behavioral analyzer with the HIGH gate.
        self.assertEqual(re.findall(r"cisco-ai-skill-scanner\S*", text),
                         ["cisco-ai-skill-scanner==2.3.3'"])
        self.assertIn('python -m venv "$RUNNER_TEMP/skill-scanner-venv"', text)
        scan = step_script(text, "Scan vendor skill directories")
        for argument in ("--use-behavioral", "--policy balanced", "--fail-on-severity high"):
            self.assertIn(argument, scan)
        self.assertIn("for candidate in plugins/vendor-*/skills; do", scan)

        # The LLM pass is opt-in by secret, and its absence is announced, not
        # fatal. What the step really passes to the scanner, and what it
        # reports afterwards, is exercised by the scan step test below.
        self.assertEqual(scan.count("--use-llm"), 1)
        self.assertIn("SKILL_SCANNER_LLM_API_KEY: ${{ secrets.SKILL_SCANNER_LLM_API_KEY }}", text)
        self.assertEqual(text.count("secrets."), 1)
        self.assertIn("the semantic LLM pass is skipped", text)

        # With no vendor package yet, the run says so and still leaves a clean summary.
        self.assertIn("No plugins/vendor-*/skills directories exist yet", text)
        self.assertIn('"status": "clean", "scanned_directories": []', scan)

        upload = text.split("- name: Preserve scan reports", 1)[1]
        self.assertIn("if: always()", upload)
        self.assertIn("actions/upload-artifact@", upload)

        # The hermetic baseline stays as it was: no scanner in ci.yml.
        ci_text = CI_WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("skill-scanner", ci_text)
        self.assertNotIn("check_vendor_license_isolation", ci_text)
        self.assertIn("# No dependency installation on purpose.", ci_text)

    def test_vendor_radar_workflow_isolates_issues_write_to_conditional_job_and_pins_shas(self):
        text = RADAR_WORKFLOW.read_text(encoding="utf-8")
        references = self.assert_actions_pinned_like_ci(text)
        self.assertEqual(
            sorted({reference.split("@")[0] for reference in references}),
            ["actions/checkout", "actions/download-artifact", "actions/upload-artifact"],
        )
        self.assert_expressions_stay_out_of_scripts(text)

        triggers = "\n".join(top_level_block(text, "on"))
        self.assertIn("    - cron: '0 13 1 * *'", triggers.splitlines())
        self.assertIn("  workflow_dispatch:", triggers.splitlines())
        self.assertNotIn("pull_request", triggers)
        self.assertEqual(top_level_block(text, "permissions"), ["  contents: read"])

        jobs = job_blocks(text)
        self.assertEqual(list(jobs), ["discover", "upsert-issue"])
        discover, upsert = jobs["discover"], jobs["upsert-issue"]

        # The one write permission in the file belongs to the issue job.
        self.assertEqual(re.findall(r"^\s+([a-z-]+): write\b", text, re.MULTILINE), ["issues"])
        self.assertIsNone(re.search(r":\s*write\b", discover))
        self.assertRegex(discover, r"\n    permissions:\n      contents: read\n(?!      )")
        self.assertRegex(
            upsert,
            r"\n    permissions:\n      contents: read\n      issues: write[^\n]*\n(?!      )",
        )

        # Discovery reads upstream and reports; it cannot touch issues.
        self.assertIn("python3 scripts/vendor_org_radar.py", discover)
        self.assertIn("has_new: ${{ steps.radar.outputs.has_new }}", discover)
        self.assertIn('echo "has_new=$has_new" >> "$GITHUB_OUTPUT"', discover)
        self.assertIn("persist-credentials: false", discover)
        self.assertNotIn("gh issue", discover)
        self.assertIn("actions/upload-artifact@", discover)

        # The issue job runs only on a positive result and never reads upstream.
        self.assertIn("\n    needs: discover\n", upsert)
        self.assertIn("\n    if: needs.discover.outputs.has_new == 'true'\n", upsert)
        self.assertIn("GH_TOKEN: ${{ github.token }}", upsert)
        self.assertIn("actions/download-artifact@", upsert)
        self.assertNotIn("vendor_org_radar.py", upsert)
        self.assertNotIn("actions/checkout", upsert)
        self.assertEqual(upsert.count("--body-file"), 2)
        self.assertNotIn("secrets.", text)

    def run_step(self, script: str, work: Path, *, cwd: Path, env: dict[str, str]):
        """Run one workflow step's shell script with ``python3`` and any stand-ins on PATH."""
        tools = work / "tools"
        tools.mkdir(exist_ok=True)
        if not (tools / "python3").exists():
            (tools / "python3").symlink_to(sys.executable)
        (work / "step.sh").write_text(script, encoding="utf-8")
        environment = {
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "RUNNER_TEMP": str(work / "runner-temp"),
            "STUB_LOG": str(work / "calls.jsonl"),
            **env,
        }
        return subprocess.run(
            [BASH, str(work / "step.sh")], cwd=cwd, env=environment,
            capture_output=True, text=True, timeout=60, check=False,
        )

    @staticmethod
    def calls(work: Path) -> list[list[str]]:
        log = work / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    @unittest.skipUnless(BASH, "the workflow step is a bash script")
    def test_scan_step_never_reports_clean_when_a_requested_analyzer_failed(self):
        script = step_script(
            SCAN_WORKFLOW.read_text(encoding="utf-8"), "Scan vendor skill directories"
        )
        key = "placeholder-" + "k" * 24
        with_llm = STATIC_ANALYZERS + ["llm_analyzer"]
        clean_static = scan_report(skill_result("hello", STATIC_ANALYZERS))
        clean_llm = scan_report(skill_result("hello", with_llm))
        provider_error = scan_report(
            skill_result("hello", with_llm, failed=[LLM_FAILURE_ENTRY],
                         findings=[LLM_FAILURE_FINDING]),
        )
        cases = (
            # label, packages -> plan, key set, exit, status, llm_analysis, incomplete packages
            ("no vendor directories", {}, True, 0, "clean", "skipped", []),
            ("no key and a clean scan", {"vendor-a": {"report": clean_static}},
             False, 0, "clean", "skipped", []),
            ("key and a completed semantic pass", {"vendor-a": {"report": clean_llm}},
             True, 0, "clean", "completed", []),
            ("key and a provider error", {"vendor-a": {"report": provider_error}},
             True, 1, "incomplete", "failed", ["vendor-a"]),
            ("key and only the failure finding",
             {"vendor-a": {"report": scan_report(
                 skill_result("hello", with_llm, findings=[LLM_FAILURE_FINDING]))}},
             True, 1, "incomplete", "failed", ["vendor-a"]),
            ("key but the semantic analyzer never ran", {"vendor-a": {"report": clean_static}},
             True, 1, "incomplete", "failed", ["vendor-a"]),
            ("key and one of two skills lost the semantic pass",
             {"vendor-a": {"report": scan_report(
                 skill_result("fine", with_llm),
                 skill_result("lost", with_llm, failed=[LLM_FAILURE_ENTRY]))}},
             True, 1, "incomplete", "failed", ["vendor-a"]),
            ("key and one of two packages lost the semantic pass",
             {"vendor-a": {"report": clean_llm}, "vendor-b": {"report": provider_error}},
             True, 1, "incomplete", "failed", ["vendor-b"]),
            ("no key and the behavioral analyzer failed",
             {"vendor-a": {"report": scan_report(skill_result(
                 "hello", STATIC_ANALYZERS,
                 failed=[{"analyzer": "behavioral_analyzer", "error": "crashed"}]))}},
             False, 1, "incomplete", "skipped", ["vendor-a"]),
            ("scanner wrote no report", {"vendor-a": {}}, True, 1, "incomplete", "failed",
             ["vendor-a"]),
            ("scanner wrote a report without results", {"vendor-a": {"report": {"results": []}}},
             False, 1, "incomplete", "skipped", ["vendor-a"]),
            ("scanner found a HIGH finding", {"vendor-a": {"report": clean_llm, "exit": 1}},
             True, 1, "failed", "completed", []),
            ("scanner failed and its semantic pass failed",
             {"vendor-a": {"report": provider_error, "exit": 1}},
             True, 1, "failed", "failed", ["vendor-a"]),
        )
        for label, plan, key_set, exit_status, status, llm_analysis, incomplete in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                checkout = work / "checkout"
                (checkout / "plugins" / "reviews" / "skills").mkdir(parents=True)
                for package in plan:
                    (checkout / "plugins" / package / "skills").mkdir(parents=True)
                write_executable(
                    work / "runner-temp" / "skill-scanner-venv" / "bin" / "skill-scanner",
                    STUB_SCANNER,
                )
                env = {"STUB_PLAN": json.dumps(plan)}
                if key_set:
                    env["SKILL_SCANNER_LLM_API_KEY"] = key
                result = self.run_step(script, work, cwd=checkout, env=env)

                self.assertEqual(result.returncode, exit_status, result.stdout + result.stderr)
                reports = work / "runner-temp" / "vendor-scan-reports"
                summary_text = (reports / "summary.json").read_text(encoding="utf-8")
                summary = json.loads(summary_text)
                self.assertEqual(summary["status"], status)
                self.assertEqual(summary["llm_analysis"], llm_analysis)
                self.assertEqual(
                    summary["incomplete_directories"],
                    [f"plugins/{package}/skills" for package in incomplete],
                )
                self.assertEqual(
                    summary["scanned_directories"],
                    [f"plugins/{package}/skills" for package in sorted(plan)],
                )
                # The invariant the review asked for: a clean verdict means every
                # analyzer that was asked to run finished, for every skill.
                if summary["status"] == "clean":
                    self.assertEqual(result.returncode, 0)
                    self.assertEqual(summary["analyzer_failures"], [])
                    self.assertIn(summary["llm_analysis"], ("skipped", "completed"))
                else:
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("::error title=Vendor skill scan::", result.stdout)
                if incomplete:
                    self.assertIn("The scan is incomplete for", result.stdout)
                for output in (summary_text, result.stdout, result.stderr):
                    self.assertNotIn(key, output)

                calls = self.calls(work)
                self.assertEqual(len(calls), len(plan))
                for call, package in zip(calls, sorted(plan)):
                    self.assertEqual(call[:2], ["scan-all", f"plugins/{package}/skills"])
                    self.assertEqual("--use-llm" in call, key_set)
                    self.assertIn("--recursive", call)
                    self.assertIn("--use-behavioral", call)
                    self.assertEqual(call[call.index("--policy") + 1], "balanced")
                    self.assertEqual(call[call.index("--fail-on-severity") + 1], "high")
                    formats = [call[i + 1] for i, item in enumerate(call) if item == "--format"]
                    self.assertEqual(formats, ["json", "sarif"])
                    self.assertEqual(
                        call[call.index("--output-json") + 1], str(reports / f"{package}.json")
                    )
                    self.assertEqual(
                        call[call.index("--output-sarif") + 1], str(reports / f"{package}.sarif")
                    )

        # The failure a provider error really produces is the one the first
        # draft of this step reported as clean with the semantic pass "on".
        failure = next(item for item in cases if item[0] == "key and a provider error")
        self.assertEqual(failure[1]["vendor-a"].get("exit", 0), 0)

    @unittest.skipUnless(BASH, "the workflow step is a bash script")
    def test_radar_issue_step_updates_only_the_issue_the_radar_opened(self):
        text = RADAR_WORKFLOW.read_text(encoding="utf-8")
        script = step_script(text, "Create or update the tracking issue")
        title = re.search(r"^\s+ISSUE_TITLE: '([^']+)'$", text, re.MULTILINE).group(1)
        marker = re.search(r"^\s+ISSUE_MARKER: '([^']+)'$", text, re.MULTILINE).group(1)
        self.assertEqual(marker, "<!-- vendor-org-radar:monthly-report -->")

        def issue(number: int, *, login: str = "app/github-actions", is_bot: bool = True,
                  issue_title: str = title, body: str | None = f"{marker}\n\nold report\n"):
            return {"number": number, "title": issue_title, "body": body,
                    "author": {"login": login, "is_bot": is_bot}}

        person = {"login": "octocat", "is_bot": False}
        cases = (
            # label, open issues, the issue expected to be edited (None means a new one),
            # and how many same-title issues must be reported as left untouched
            ("no open issue", [], None, 0),
            ("the radar's own issue", [issue(7)], 7, 0),
            ("a person's issue with the same title",
             [issue(3, **person, body="my notes")], None, 1),
            ("a person's issue with an empty body", [issue(3, **person, body=None)], None, 1),
            ("a person's issue that copied the marker", [issue(4, **person)], None, 1),
            ("an Actions issue with the title but no marker",
             [issue(5, body="other job")], None, 1),
            ("an Actions issue with the marker but another title",
             [issue(6, issue_title=title + " (archive)")], None, 0),
            ("another bot's issue with the marker", [issue(8, login="app/dependabot")], None, 1),
            ("a person's issue beside the radar's own",
             [issue(9, **person, body="my notes"), issue(7)], 7, 1),
            ("two of the radar's own issues", [issue(2), issue(7)], 7, 0),
            ("the bot login as the REST API spells it",
             [issue(7, login="github-actions[bot]")], 7, 0),
        )
        for label, open_issues, expected, untouched in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                write_executable(work / "tools" / "gh", STUB_GH)
                report = work / "runner-temp" / "vendor-radar" / "report.md"
                report.parent.mkdir(parents=True)
                report.write_text("# Vendor skill radar\n\n- `a/SKILL.md`\n", encoding="utf-8")
                result = self.run_step(script, work, cwd=work, env={
                    "STUB_ISSUES": json.dumps(open_issues),
                    "STUB_BODY": str(work / "sent-body.md"),
                    "ISSUE_TITLE": title, "ISSUE_MARKER": marker,
                    "GH_TOKEN": "placeholder", "GH_REPO": "example/repository",
                    "GITHUB_SERVER_URL": "https://github.com",
                    "GITHUB_REPOSITORY": "example/repository", "GITHUB_RUN_ID": "1",
                })
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

                listed, *writes = self.calls(work)
                self.assertEqual(listed[:2], ["issue", "list"])
                self.assertEqual(listed[listed.index("--state") + 1], "open")
                self.assertEqual(listed[listed.index("--json") + 1], "number,title,body,author")
                # Exactly one write, and never an edit of an issue the radar did not open.
                self.assertEqual(len(writes), 1, writes)
                (write,) = writes
                if expected is None:
                    self.assertEqual(write[:2], ["issue", "create"])
                    self.assertEqual(write[write.index("--title") + 1], title)
                else:
                    self.assertEqual(write[:3], ["issue", "edit", str(expected)])
                notice = f"Left {untouched} open issue(s) with the same title untouched"
                if untouched:
                    self.assertIn(notice, result.stderr)
                else:
                    self.assertNotIn("untouched", result.stderr)

                # Whatever is written carries the marker, so next month can find it.
                sent = (work / "sent-body.md").read_text(encoding="utf-8")
                self.assertTrue(sent.startswith(marker + "\n"))
                self.assertIn("- `a/SKILL.md`", sent)
                self.assertIn("https://github.com/example/repository/actions/runs/1", sent)

        # A report too long for an issue body is cut, and still starts with the marker.
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            write_executable(work / "tools" / "gh", STUB_GH)
            report = work / "runner-temp" / "vendor-radar" / "report.md"
            report.parent.mkdir(parents=True)
            report.write_text(
                "# Vendor skill radar\n"
                + "".join(f"- `s/{n:05d}/SKILL.md`\n" for n in range(4000)),
                encoding="utf-8",
            )
            result = self.run_step(script, work, cwd=work, env={
                "STUB_ISSUES": "[]", "STUB_BODY": str(work / "sent-body.md"),
                "ISSUE_TITLE": title, "ISSUE_MARKER": marker,
                "GH_TOKEN": "placeholder", "GH_REPO": "example/repository",
                "GITHUB_SERVER_URL": "https://github.com",
                "GITHUB_REPOSITORY": "example/repository", "GITHUB_RUN_ID": "1",
            })
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            sent = (work / "sent-body.md").read_text(encoding="utf-8")
            self.assertTrue(sent.startswith(marker + "\n"))
            self.assertLess(len(sent), 65536)
            self.assertIn("The report was cut to fit an issue body", sent)


if __name__ == "__main__":
    unittest.main()
