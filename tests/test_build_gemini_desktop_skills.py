"""The Gemini Desktop bundle compiler and its 31-skill profile.

Standard library only. Every build goes to a temporary directory, so the
repository's own ``build/gemini-desktop`` output is never created or changed.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_gemini_desktop_skills.py"
PROFILE = ROOT / "schemas" / "gemini-desktop-profile.json"
PLUGINS = ROOT / "plugins"


def _load():
    spec = importlib.util.spec_from_file_location("build_gemini_desktop_skills_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


COMPILER = _load()
FOLDER = "${GEMINI_CONNECTED_FOLDER}"
EM_DASH, EN_DASH = "\u2014", "\u2013"
COMMIT = re.compile(r"[0-9a-f]{40}")

# name -> (source package, source skill): what issue #418 names, in its order.
ENABLED = {
    "strategy": ("strategy", "strategy"),
    "ideate": ("ideate", "ideate"),
    "brainstorm": ("brainstorm", "brainstorm"),
    "plan": ("plan", "plan"),
    "doc-review": ("reviews", "doc-review"),
    "investigate": ("investigate", "investigate"),
    "infiquetra-board-ops": ("mission-control", "board-ops"),
    "infiquetra-issue-authoring": ("mission-control", "issues"),
    "infiquetra-role-dispatch": ("agent-launcher", "agent-launcher"),
    "deep-research": ("ideate", "deep-research"),
    "gemini-frontend-design": ("web-and-prototype", "frontend-design"),
    "modern-web-guidance": ("web-and-prototype", "modern-web-guidance"),
    "prototype-fast": ("vendor-gamedev-skills", "prototype-fast"),
    "game-docs": ("vendor-gamedev-skills", "game-docs"),
    "aws-iam-guardrails": ("vendor-aws-iam", "aws-iam"),
    "sharp-edges": ("vendor-trailofbits", "sharp-edges"),
    "swift-apple-priors": ("vendor-apple-swift", "swiftui-expert-skill"),
    "react-composition-priors": ("vendor-vercel-react", "composition-patterns"),
    "wear-compose-m3": ("vendor-android", "wear-compose-m3"),
}
STANDBY = {
    "code-review": ("reviews", "code-review"),
    "security-review": ("reviews", "security-review"),
    "visual-review": ("reviews", "visual-review"),
    "review-setup": ("reviews", "review-setup"),
    "board-admin": ("mission-control", "board-admin"),
    "deploy-state": ("deploy", "deploy-state"),
    "cdk-polyglot-lambda": ("aws-serverless-polyglot", "cdk-polyglot-lambda"),
    "dynamodb-multitenant-guard": ("aws-serverless-polyglot", "dynamodb-multitenant-guard"),
    "rust-ffi-determinism": ("rust-native-ffi", "rust-ffi-determinism"),
    "eval-corpus-hygiene": ("eval-driven-dev", "eval-corpus-hygiene"),
    "playwright-cli": ("vendor-playwright-cli", "playwright-cli"),
    "stripe-best-practices": ("vendor-stripe", "stripe-best-practices"),
}
CATALOG_KEYS = [
    "name", "enabled", "custody", "description", "source_package", "source_skill",
    "source_sha256", "compiled_sha256", "path",
]
EXTERNAL_KEYS = [
    "name", "enabled", "custody", "description", "source_package", "source_skill",
    "source_sha256", "expected_sha256", "compiled_sha256", "path",
]
FOOTER_LINES = 4
TRIM_NOTE_LINES = 2


def sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def run(*arguments: object) -> tuple[int, str, str]:
    """Run the compiler in process. Returns its exit status, stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = COMPILER.main([str(argument) for argument in arguments])
    return status, out.getvalue(), err.getvalue()


def tree(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*")) if path.is_file()
    }


def skill_text(name: str, description: str, body: list[str]) -> str:
    return "\n".join(["---", f"name: {name}", f"description: {description}", "---", *body]) + "\n"


def catalog_entry(name: str, package: str = "demo", skill: str | None = None, **more: object):
    return {
        "name": name, "enabled": True, "custody": "catalog",
        "source_package": package, "source_skill": skill or name, **more,
    }


class Fixture:
    """A small catalog checkout in a temporary directory."""

    def __init__(self, directory: str) -> None:
        self.root = Path(directory) / "catalog"
        self.out = Path(directory) / "out"
        (self.root / "plugins").mkdir(parents=True)
        (self.root / "schemas").mkdir()
        self.profile = self.root / "schemas" / "gemini-desktop-profile.json"

    def skill(self, package: str, skill: str, text: str) -> Path:
        path = self.root / "plugins" / package / "skills" / skill / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_profile(self, *entries: dict[str, object], **top: object) -> None:
        document = {"schema_version": "1", "skills": list(entries), **top}
        self.profile.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def build(self, *extra: object) -> tuple[int, str, str]:
        return run("--root", self.root, "--out", self.out, *extra)

    def check(self) -> tuple[int, str, str]:
        return self.build("--check")

    def manifest(self) -> dict[str, object]:
        return json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))

    def compiled(self, name: str) -> str:
        return (self.out / name / "SKILL.md").read_text(encoding="utf-8")


class GeminiDesktopCompilerTests(unittest.TestCase):
    def test_compiles_real_31_skill_profile_including_investigate_projection_and_manifest_digests(
        self,
    ):
        profile = json.loads(PROFILE.read_text(encoding="utf-8"))
        self.assertEqual(profile["schema_version"], "1")
        entries = {entry["name"]: entry for entry in profile["skills"]}
        self.assertEqual(len(profile["skills"]), 31)
        self.assertEqual(len(entries), 31)
        self.assertEqual([name for name, entry in entries.items() if entry["enabled"]],
                         list(ENABLED))
        self.assertEqual([name for name, entry in entries.items() if not entry["enabled"]],
                         list(STANDBY))
        for name, (package, skill) in {**ENABLED, **STANDBY}.items():
            self.assertEqual(entries[name]["custody"], "catalog", name)
            self.assertEqual(
                (entries[name]["source_package"], entries[name]["source_skill"]),
                (package, skill), name,
            )
            self.assertTrue((PLUGINS / package / "skills" / skill / "SKILL.md").is_file(), name)

        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "bundle"
            status, stdout, stderr = run("--out", out)
            self.assertEqual(status, 0, stderr)
            self.assertIn("31 skill document(s) for 31 profile entries (19 enabled)", stdout)
            files = tree(out)
            self.assertEqual(
                set(files), {"manifest.json"} | {f"{name}/SKILL.md" for name in entries}
            )

            manifest = json.loads(files["manifest.json"])
            self.assertEqual(
                list(manifest),
                ["schema_version", "catalog_commit", "total_enabled_chars", "max_enabled_chars",
                 "skills"],
            )
            self.assertEqual(manifest["schema_version"], "1")
            self.assertEqual(manifest["max_enabled_chars"], 8000)
            self.assertTrue(
                manifest["catalog_commit"] == "unknown"
                or COMMIT.fullmatch(manifest["catalog_commit"])
            )
            records = manifest["skills"]
            self.assertEqual([record["name"] for record in records], sorted(entries))

            too_long_without_trim = set()
            for record in records:
                name = record["name"]
                package, skill = {**ENABLED, **STANDBY}[name]
                source = PLUGINS / package / "skills" / skill / "SKILL.md"
                compiled = files[f"{name}/SKILL.md"]
                text = compiled.decode("utf-8")
                with self.subTest(skill=name):
                    self.assertEqual(list(record), CATALOG_KEYS)
                    self.assertEqual(record["enabled"], name in ENABLED)
                    self.assertEqual(record["custody"], "catalog")
                    self.assertEqual((record["source_package"], record["source_skill"]),
                                     (package, skill))
                    self.assertEqual(record["source_sha256"], sha256(source.read_bytes()))
                    self.assertEqual(record["compiled_sha256"], sha256(compiled))
                    self.assertEqual(record["path"], f"{name}/SKILL.md")

                    lines = text.split("\n")
                    self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"))
                    self.assertLessEqual(len(lines) - 1, 350)
                    self.assertEqual(lines[0], "---")
                    frontmatter = lines[1:lines.index("---", 1)]
                    self.assertIn(f"name: {name}", frontmatter)
                    self.assertEqual(
                        record["description"], COMPILER.read_description(frontmatter, name)
                    )
                    self.assertNotIn(EM_DASH, text)
                    self.assertNotIn(EN_DASH, text)
                    self.assertNotIn("CLAUDE_PLUGIN_ROOT", text)
                    self.assertNotIn("\r", text)
                    self.assertIn(
                        f"Compiled for Gemini Desktop from `plugins/{package}/skills/{skill}/"
                        "SKILL.md`", lines[-2] if "Trimmed at a heading" not in lines[-2]
                        else lines[-4],
                    )

                    source_lines = len(source.read_text(encoding="utf-8").split("\n")) - 1
                    inlined = entries[name].get("inline_references", [])
                    if not inlined and source_lines + FOOTER_LINES > 350:
                        too_long_without_trim.add(name)
                    trimmed = "Trimmed at a heading to stay within 350 lines." in text
                    self.assertEqual(trimmed, name in too_long_without_trim)

            # Exactly the sources that cannot fit declare the projection.
            self.assertEqual(
                too_long_without_trim, {"investigate", "wear-compose-m3", "playwright-cli"}
            )
            self.assertEqual(
                {name for name, entry in entries.items() if "projection" in entry},
                too_long_without_trim,
            )
            for name in too_long_without_trim:
                self.assertEqual(entries[name]["projection"], "heading-trim")

            # investigate: 379 source lines, cut at the last heading at or before
            # line 340, which is "Hard boundary" on line 339.
            source = (PLUGINS / "investigate" / "skills" / "investigate" / "SKILL.md").read_text(
                encoding="utf-8"
            )
            self.assertEqual(len(source.split("\n")) - 1, 379)
            self.assertEqual(source.split("\n")[338], "## Hard boundary")
            investigate = files["investigate/SKILL.md"].decode("utf-8").split("\n")[:-1]
            kept = [line.translate({ord(EM_DASH): "-", ord(EN_DASH): "-"})
                    for line in source.split("\n")[:338]]
            while not kept[-1].strip() or kept[-1] == "---":
                kept.pop()
            self.assertEqual(investigate[:len(kept)], kept)
            self.assertEqual(len(investigate), len(kept) + FOOTER_LINES + TRIM_NOTE_LINES)
            self.assertNotIn("## Hard boundary", investigate)
            self.assertIn("## Phase 4 - Report + route", investigate)
            self.assertEqual(
                investigate[-1],
                "Trimmed at a heading to stay within 350 lines. Sections left out: Hard "
                f"boundary; Reference files. Read them in `{FOLDER}/plugins/investigate/skills/"
                "investigate/SKILL.md`.",
            )

            # The listing budget is computed over exactly what the manifest holds.
            listing = "\n".join(
                f"- {record['name']}: {record['description']}"
                for record in records if record["enabled"]
            )
            self.assertEqual(manifest["total_enabled_chars"], len(listing))
            self.assertLessEqual(manifest["total_enabled_chars"], 8000)

            # A second build is byte for byte the same, and --check agrees.
            again = Path(directory) / "again"
            self.assertEqual(run("--out", again)[0], 0)
            self.assertEqual(tree(again), files)
            status, stdout, stderr = run("--out", out, "--check")
            self.assertEqual(status, 0, stderr)
            self.assertIn("is current", stdout)
            self.assertEqual(tree(out), files)

        # Generated output stays out of Git, and the retired Gemini CLI target
        # stays out of the client installer.
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("build/", ignored)
        installer = (ROOT / "scripts" / "install_client.py").read_text(encoding="utf-8")
        clients = re.search(r"^CLIENTS = \((.*?)^\)", installer, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(clients)
        self.assertNotIn("gemini", clients.group(1))

    def test_normalizes_em_dashes_rewrites_claude_plugin_root_and_fails_on_unprojected_over_350_lines(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory)
            (fixture.root / "plugins" / "other").mkdir()
            body = [
                "# Demo",
                "",
                f"Dashes {EM_DASH} both kinds {EN_DASH} become hyphens.",
                "",
                "```bash",
                "# CLAUDE_PLUGIN_ROOT is the package root.",
                'if [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then',
                '  S="$CLAUDE_PLUGIN_ROOT/scripts/run.py"',
                "fi",
                'T="${CLAUDE_PLUGIN_ROOT:-$SKILL_DIR/../..}/scripts/other.py"',
                "```",
                "",
                "From the package root the files are `${CLAUDE_PLUGIN_ROOT}/skills/demo/scripts/`.",
                "Run `python3 plugins/demo/skills/demo/scripts/check.py` or read `plugins/other`.",
                "Left alone: plugins/not-a-package/x, ./plugins/demo/x, my-plugins/demo/x and",
                "https://github.com/example/catalog/blob/main/plugins/demo/README.md.",
            ]
            fixture.skill("demo", "demo", skill_text(
                "demo", f"Reviews a change {EM_DASH} pages 3{EN_DASH}4.", body))
            fixture.write_profile(catalog_entry("renamed-demo", skill="demo"))
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)

            root = f"{FOLDER}/plugins/demo"
            self.assertEqual(fixture.compiled("renamed-demo").split("\n"), [
                "---",
                "name: renamed-demo",
                "description: Reviews a change - pages 3-4.",
                "---",
                "# Demo",
                "",
                "Dashes - both kinds - become hyphens.",
                "",
                "```bash",
                f"# {root} is the package root.",
                f'if [ -n "{root}" ]; then',
                f'  S="{root}/scripts/run.py"',
                "fi",
                f'T="{root}/scripts/other.py"',
                "```",
                "",
                f"From the package root the files are `{root}/skills/demo/scripts/`.",
                f"Run `python3 {root}/skills/demo/scripts/check.py` or read "
                f"`{FOLDER}/plugins/other`.",
                "Left alone: plugins/not-a-package/x, ./plugins/demo/x, my-plugins/demo/x and",
                "https://github.com/example/catalog/blob/main/plugins/demo/README.md.",
                "",
                "---",
                "",
                "Compiled for Gemini Desktop from `plugins/demo/skills/demo/SKILL.md` in the "
                f"infiquetra-agent-plugins catalog. `{FOLDER}` stands for the Connected Folder "
                "that holds a checkout of that repository. A path this skill gives relative to "
                "its own directory, such as `references/` or `scripts/`, is under "
                f"`{FOLDER}/plugins/demo/skills/demo/`.",
                "",
            ])
            self.assertEqual(fixture.manifest()["skills"][0]["description"],
                             "Reviews a change - pages 3-4.")

            def rebuild(text: str, **more: object) -> tuple[int, str]:
                fixture.skill("demo", "demo", text)
                fixture.write_profile(catalog_entry("renamed-demo", skill="demo", **more))
                before = tree(fixture.out)
                status, _stdout, stderr = fixture.build()
                if status:
                    # A failed build writes nothing.
                    self.assertEqual(tree(fixture.out), before)
                return status, stderr

            # A longer name that contains the variable's name is not a reference the
            # compiler knows how to rewrite, so the last check refuses the document.
            status, stderr = rebuild(skill_text(
                "demo", "Demo.", ["Set MY_CLAUDE_PLUGIN_ROOT_DIR first."]))
            self.assertEqual(status, 1)
            self.assertIn("skill renamed-demo: the compiled document still names "
                          "CLAUDE_PLUGIN_ROOT", stderr)

            # An expansion the compiler cannot rewrite stops the build.
            status, stderr = rebuild(skill_text(
                "demo", "Demo.", ['X="${CLAUDE_PLUGIN_ROOT:-${HOME}/plugins}"']))
            self.assertEqual(status, 1)
            self.assertIn("skill renamed-demo: holds a ${CLAUDE_PLUGIN_ROOT} expansion this "
                          "compiler cannot rewrite", stderr)

            def numbered(count: int, headings: dict[int, str] | None = None) -> str:
                """A source of exactly ``count`` lines, with headings on the given lines."""
                lines = ["---", "name: demo", "description: Demo.", "---"]
                for number in range(5, count + 1):
                    lines.append((headings or {}).get(number, f"Line {number}."))
                return "\n".join(lines) + "\n"

            # 346 source lines plus the 4-line footer is exactly 350: accepted.
            status, stderr = rebuild(numbered(346))
            self.assertEqual(status, 0, stderr)
            self.assertEqual(len(fixture.compiled("renamed-demo").split("\n")) - 1, 350)

            # One line more, with no projection declared: refused, naming the skill and count.
            status, stderr = rebuild(numbered(347))
            self.assertEqual(status, 1)
            self.assertIn(
                "skill renamed-demo: compiles to 351 lines, over the 350-line limit, and its "
                'profile entry does not declare "projection": "heading-trim"', stderr,
            )
            status, stderr = rebuild(numbered(400))
            self.assertEqual(status, 1)
            self.assertIn("skill renamed-demo: compiles to 404 lines", stderr)

            # With the projection: cut at the last heading at or before line 340.
            # A heading on line 341, and a heading-like line inside a code fence, do not count.
            headings = {
                10: "# Demo", 100: "## Kept", 200: "```text", 201: "## Not a heading",
                202: "```", 299: "---", 300: "## Third `part`", 341: "### Too late",
                390: "## Last ##",
            }
            status, stderr = rebuild(numbered(400, headings), projection="heading-trim")
            self.assertEqual(status, 0, stderr)
            trimmed = fixture.compiled("renamed-demo").split("\n")[:-1]
            self.assertEqual(trimmed[4:298], numbered(400, headings).split("\n")[4:298])
            self.assertEqual(trimmed[298:], [
                "",
                "---",
                "",
                trimmed[301],
                "",
                "Trimmed at a heading to stay within 350 lines. Sections left out: Third `part`; "
                f"Too late; Last. Read them in `{FOLDER}/plugins/demo/skills/demo/SKILL.md`.",
            ])
            self.assertTrue(trimmed[301].startswith("Compiled for Gemini Desktop from "))
            self.assertLessEqual(len(trimmed), 350)

            # A heading exactly on line 340 is the boundary; the source's first 339 lines stay.
            status, stderr = rebuild(numbered(400, {340: "## On the line"}),
                                     projection="heading-trim")
            self.assertEqual(status, 0, stderr)
            trimmed = fixture.compiled("renamed-demo").split("\n")[:-1]
            self.assertEqual(len(trimmed), 339 + FOOTER_LINES + TRIM_NOTE_LINES)
            self.assertIn("Sections left out: On the line.", trimmed[-1])

            # The projection is used only when needed, and cannot invent a boundary.
            status, stderr = rebuild(numbered(346), projection="heading-trim")
            self.assertEqual(status, 0, stderr)
            self.assertNotIn("Trimmed at a heading", fixture.compiled("renamed-demo"))
            for label, source_headings in (
                ("no heading at all", {}),
                ("only a heading after line 340", {341: "## Too late"}),
                ("only a heading inside a fence", {50: "```", 60: "## Fenced", 70: "```"}),
                ("only a heading before any content", {5: "## First"}),
            ):
                with self.subTest(no_boundary=label):
                    status, stderr = rebuild(numbered(400, source_headings),
                                             projection="heading-trim")
                    self.assertEqual(status, 1)
                    self.assertIn(
                        "skill renamed-demo: compiles to 404 lines and has no heading at or "
                        "before line 340 to trim at", stderr,
                    )

            # A description override replaces the description; an inlined reference is
            # appended as a section, rewritten like the rest, and counts toward the limit.
            reference = fixture.root / "plugins" / "demo" / "skills" / "demo" / "references"
            reference.mkdir()
            (reference / "guide.md").write_text(
                f"# Guide\n\nUse `$CLAUDE_PLUGIN_ROOT/x` {EM_DASH} carefully.\n\n", encoding="utf-8")
            status, stderr = rebuild(
                "---\nname: demo\ndescription: >-\n  Folded\n  over lines.\nlicense: MIT\n---\n"
                "# Demo\n",
                description_override=f"Short {EN_DASH} for the listing.",
                inline_references=["references/guide.md"],
            )
            self.assertEqual(status, 0, stderr)
            self.assertEqual(fixture.compiled("renamed-demo").split("\n")[:13], [
                "---",
                "name: renamed-demo",
                'description: "Short - for the listing."',
                "license: MIT",
                "---",
                "# Demo",
                "",
                "---",
                "",
                "## Inlined reference: `references/guide.md`",
                "",
                "# Guide",
                "",
            ])
            self.assertIn(f"Use `{root}/x` - carefully.", fixture.compiled("renamed-demo"))
            self.assertEqual(fixture.manifest()["skills"][0]["description"],
                             "Short - for the listing.")
            (reference / "long.md").write_text("Line.\n" * 340, encoding="utf-8")
            status, stderr = rebuild(numbered(20), inline_references=["references/long.md"])
            self.assertEqual(status, 1)
            self.assertIn("skill renamed-demo: compiles to 369 lines", stderr)

            # A source that is missing, or not what the compiler expects, stops the build.
            for label, text, message in (
                ("no frontmatter", "# Demo\n", "does not start with YAML frontmatter"),
                ("unclosed frontmatter", "---\nname: demo\n", "the YAML frontmatter is not closed"),
                ("no name", "---\ndescription: Demo.\n---\n", "the frontmatter has no name"),
                ("no description", "---\nname: demo\n---\n", "the frontmatter has no description"),
                ("empty description", "---\nname: demo\ndescription: ''\n---\n",
                 "the description is empty"),
            ):
                with self.subTest(source=label):
                    status, stderr = rebuild(text)
                    self.assertEqual(status, 1)
                    self.assertIn(f"skill renamed-demo: {message}", stderr)
            fixture.write_profile(catalog_entry("absent"))
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 1)
            self.assertIn("skill absent: plugins/demo/skills/absent/SKILL.md does not exist", stderr)

    def test_enforces_8000_char_cap_accepting_8000_and_rejecting_8001(self):
        self.assertEqual(COMPILER.MAX_GEMINI_DESKTOP_CHARS, 8000)
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory)

            def describe(alpha: int, beta: int, standby: int = 50) -> None:
                for skill, length in (("alpha", alpha), ("beta", beta), ("standby", standby)):
                    fixture.skill("demo", skill, skill_text(skill, "d" * length, ["# Body"]))

            # "- alpha: " is 9 characters, "- beta: " is 8, and one newline joins the two
            # lines, so the listing is the two description lengths plus 18.
            entries = [
                catalog_entry("beta"), catalog_entry("alpha"),
                {**catalog_entry("standby"), "enabled": False},
            ]
            fixture.write_profile(*entries)
            describe(5000, 2982)
            status, stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            manifest = fixture.manifest()
            self.assertEqual(manifest["total_enabled_chars"], 8000)
            self.assertEqual(manifest["max_enabled_chars"], 8000)
            self.assertEqual(
                manifest["total_enabled_chars"],
                len("- alpha: " + "d" * 5000 + "\n" + "- beta: " + "d" * 2982),
            )
            self.assertIn("8000 of 8000 characters", stdout)
            accepted = tree(fixture.out)

            # One character more is refused, names every enabled description length,
            # longest first, and leaves the earlier bundle untouched.
            describe(5000, 2983)
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 1)
            self.assertIn(
                "error: the enabled skill listing is 8001 characters, over the 8000-character "
                "limit. Description lengths: alpha (5000), beta (2983)", stderr,
            )
            self.assertNotIn("standby", stderr)
            self.assertEqual(tree(fixture.out), accepted)
            self.assertEqual(fixture.check()[0], 1)

            # A standby skill never counts, however long its description.
            describe(5000, 2982, standby=9000)
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            self.assertEqual(fixture.manifest()["total_enabled_chars"], 8000)

            # Enabling it does count, and an override is what gets measured.
            entries[2] = catalog_entry("standby")
            fixture.write_profile(*entries)
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 1)
            self.assertIn("listing is 17012 characters", stderr)
            self.assertIn("standby (9000), alpha (5000), beta (2982)", stderr)
            entries[2] = catalog_entry("standby", description_override="Short.")
            entries[1] = catalog_entry("alpha", description_override="a" * 4982)
            fixture.write_profile(*entries)
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            self.assertEqual(
                fixture.manifest()["total_enabled_chars"], 4982 + 2982 + 6 + 9 + 8 + 11 + 2
            )
            self.assertEqual(fixture.manifest()["total_enabled_chars"], 8000)

            # An external skill has no document here but still takes listing room.
            external = {
                "name": "outside", "enabled": True, "custody": "external-gemini-only",
                "description": "e", "expected_sha256": "a" * 64,
            }
            fixture.write_profile(*entries, external)
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 1)
            self.assertIn("listing is 8013 characters", stderr)

    def test_external_gemini_only_manifest_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory)
            fixture.skill("demo", "local", skill_text("local", "From the catalog.", ["# Local"]))
            digest = sha256(b"a skill authored only in Gemini Desktop\n")
            external = {
                "name": "outside-research", "enabled": True, "custody": "external-gemini-only",
                "description": f"Researches a question {EM_DASH} with citations.",
                "expected_sha256": digest,
            }
            parked = {**external, "name": "parked", "enabled": False}
            fixture.write_profile(external, catalog_entry("local"), parked)
            status, stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            self.assertIn("Compiled 1 skill document(s) for 3 profile entries (2 enabled)", stdout)

            # Nothing is compiled for an external skill: no directory, no document.
            self.assertEqual(set(tree(fixture.out)), {"manifest.json", "local/SKILL.md"})
            manifest = fixture.manifest()
            records = {record["name"]: record for record in manifest["skills"]}
            self.assertEqual(list(records), ["local", "outside-research", "parked"])
            self.assertEqual(list(records["outside-research"]), EXTERNAL_KEYS)
            self.assertEqual(records["outside-research"], {
                "name": "outside-research", "enabled": True, "custody": "external-gemini-only",
                "description": "Researches a question - with citations.",
                "source_package": None, "source_skill": None, "source_sha256": None,
                "expected_sha256": digest, "compiled_sha256": None, "path": None,
            })
            self.assertEqual(records["parked"]["enabled"], False)
            self.assertEqual(records["parked"]["expected_sha256"], digest)
            self.assertEqual(list(records["local"]), CATALOG_KEYS)
            self.assertNotIn("expected_sha256", records["local"])
            self.assertEqual(records["local"]["path"], "local/SKILL.md")
            self.assertEqual(
                manifest["total_enabled_chars"],
                len("- local: From the catalog.\n"
                    "- outside-research: Researches a question - with citations."),
            )
            self.assertEqual(manifest["catalog_commit"], "unknown")
            self.assertEqual(fixture.check()[0], 0)

            # A profile of external skills alone is a manifest and nothing else.
            fixture.write_profile(external)
            status, stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            self.assertIn("Removed stale skill directory local.", stdout)
            self.assertEqual(set(tree(fixture.out)), {"manifest.json"})

            # The profile is closed: an entry that is not exactly one of the two shapes,
            # or a profile that is not the declared shape, stops the build.
            good = catalog_entry("local")
            refused = (
                ("external without a digest",
                 [{key: value for key, value in external.items() if key != "expected_sha256"}],
                 "an external-gemini-only entry needs expected_sha256"),
                ("external without a description",
                 [{key: value for key, value in external.items() if key != "description"}],
                 "an external-gemini-only entry needs description"),
                ("external with a short digest", [{**external, "expected_sha256": "a" * 63}],
                 "expected_sha256 must be 64 lowercase hexadecimal digits"),
                ("external with an uppercase digest", [{**external, "expected_sha256": "A" * 64}],
                 "expected_sha256 must be 64 lowercase hexadecimal digits"),
                ("external with a source", [{**external, "source_package": "demo"}],
                 "an external-gemini-only entry does not take source_package"),
                ("external with a projection", [{**external, "projection": "heading-trim"}],
                 "an external-gemini-only entry does not take projection"),
                ("external with a two-line description",
                 [{**external, "description": "one\ntwo"}],
                 "description must be one non-empty line"),
                ("catalog with a digest", [{**good, "expected_sha256": digest}],
                 "a catalog entry does not take expected_sha256"),
                ("catalog with a description", [{**good, "description": "x"}],
                 "a catalog entry does not take description"),
                ("catalog without a source skill",
                 [{key: value for key, value in good.items() if key != "source_skill"}],
                 "a catalog entry needs source_skill"),
                ("catalog source outside plugins", [{**good, "source_package": "../schemas"}],
                 "source_package must be a package or skill directory name"),
                ("unknown projection", [{**good, "projection": "summarize"}],
                 'projection must be "heading-trim" when present'),
                ("reference outside the skill", [{**good, "inline_references": ["../x.md"]}],
                 "must be a relative POSIX path that stays inside the skill directory"),
                ("absolute reference", [{**good, "inline_references": ["/etc/hostname"]}],
                 "must be a relative POSIX path that stays inside the skill directory"),
                ("reference that is the skill", [{**good, "inline_references": ["SKILL.md"]}],
                 "must not be the skill document itself"),
                ("repeated reference", [{**good, "inline_references": ["a.md", "a.md"]}],
                 "inline_references repeats a path"),
                ("references not a list", [{**good, "inline_references": "a.md"}],
                 "inline_references must be a list"),
                ("blank override", [{**good, "description_override": " "}],
                 "description_override must be one non-empty line"),
                ("unknown custody", [{**good, "custody": "vendor"}],
                 'custody must be "catalog" or "external-gemini-only"'),
                ("enabled as text", [{**good, "enabled": "true"}],
                 "enabled must be true or false"),
                ("name with a capital", [{**good, "name": "Local"}],
                 "name must be lowercase letters, digits and single hyphens"),
                ("name that is a path", [{**good, "name": "../local"}],
                 "name must be lowercase letters, digits and single hyphens"),
                ("repeated name", [good, {**external, "name": "local"}],
                 "the skill name local is declared twice"),
                ("entry that is not an object", ["local"], "must be an object"),
                ("no skills", [], "skills must be a non-empty list"),
            )
            before = tree(fixture.out)
            for label, entries, message in refused:
                with self.subTest(profile=label):
                    fixture.write_profile(*entries)
                    status, _stdout, stderr = fixture.build()
                    self.assertEqual(status, 1)
                    self.assertIn(message, stderr)
                    self.assertEqual(tree(fixture.out), before)
                    self.assertEqual(fixture.check()[0], 1)
            for label, text, message in (
                ("wrong schema version",
                 json.dumps({"schema_version": "2", "skills": [good]}),
                 'schema_version must be "1"'),
                ("unknown top-level key",
                 json.dumps({"schema_version": "1", "skills": [good], "extra": 1}),
                 "does not take the top-level key extra"),
                ("not an object", "[]", "must be a JSON object"),
                ("not JSON", "{not json", "not valid JSON"),
            ):
                with self.subTest(profile=label):
                    fixture.profile.write_text(text, encoding="utf-8")
                    status, _stdout, stderr = fixture.build()
                    self.assertEqual(status, 1)
                    self.assertIn(message, stderr)
            fixture.profile.unlink()
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 1)
            self.assertIn("could not be read", stderr)

    def test_check_mode_detects_stale_compiled_bundle_when_upstream_skill_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory)
            alpha = fixture.skill("demo", "alpha", skill_text("alpha", "First.", ["# Alpha"]))
            fixture.skill("demo", "beta", skill_text("beta", "Second.", ["# Beta"]))
            fixture.write_profile(catalog_entry("alpha"), catalog_entry("beta"))

            # Nothing built yet: --check fails and creates nothing.
            status, _stdout, stderr = fixture.check()
            self.assertEqual(status, 1)
            self.assertIn("is not a directory", stderr)
            self.assertFalse(fixture.out.exists())

            self.assertEqual(fixture.build()[0], 0)
            built = tree(fixture.out)
            status, stdout, stderr = fixture.check()
            self.assertEqual((status, stderr), (0, ""))
            self.assertIn("is current", stdout)

            # The upstream skill changes by one line: the bundle is stale, --check says
            # which document, and it does not repair anything.
            alpha.write_text(skill_text("alpha", "First.", ["# Alpha", "", "A new rule."]),
                             encoding="utf-8")
            status, _stdout, stderr = fixture.check()
            self.assertEqual(status, 1)
            self.assertIn("error: alpha/SKILL.md differs from a fresh compilation", stderr)
            self.assertIn("error: manifest.json differs from a fresh compilation", stderr)
            self.assertNotIn("beta/SKILL.md", stderr)
            self.assertIn("is stale: 2 difference(s)", stderr)
            self.assertEqual(tree(fixture.out), built)

            # The same through the command a person runs.
            command = [sys.executable, str(SCRIPT), "--root", str(fixture.root),
                       "--out", str(fixture.out)]
            stale = subprocess.run([*command, "--check"], capture_output=True, text=True,
                                   timeout=60, check=False)
            self.assertEqual(stale.returncode, 1, stale.stdout)
            self.assertIn("alpha/SKILL.md differs from a fresh compilation", stale.stderr)
            rebuilt = subprocess.run(command, capture_output=True, text=True, timeout=60,
                                     check=False)
            self.assertEqual(rebuilt.returncode, 0, rebuilt.stderr)
            current = subprocess.run([*command, "--check"], capture_output=True, text=True,
                                     timeout=60, check=False)
            self.assertEqual(current.returncode, 0, current.stderr)
            built = tree(fixture.out)
            self.assertIn(b"A new rule.", built["alpha/SKILL.md"])
            record = fixture.manifest()["skills"][0]
            self.assertEqual(record["source_sha256"], sha256(alpha.read_bytes()))
            self.assertEqual(record["compiled_sha256"], sha256(built["alpha/SKILL.md"]))

            # Every other way the output can drift is a difference too.
            def restore() -> None:
                for path in sorted(fixture.out.rglob("*"), reverse=True):
                    if path.is_dir() and not path.is_symlink():
                        path.rmdir()
                    else:
                        path.unlink()
                for relative, payload in built.items():
                    (fixture.out / relative).parent.mkdir(parents=True, exist_ok=True)
                    (fixture.out / relative).write_bytes(payload)
                self.assertEqual(fixture.check()[0], 0)

            def edit_compiled() -> None:
                (fixture.out / "beta" / "SKILL.md").write_bytes(built["beta/SKILL.md"] + b"\n")

            def edit_manifest() -> None:
                manifest = fixture.manifest()
                manifest["total_enabled_chars"] += 1
                (fixture.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                                           encoding="utf-8")

            def remove_document() -> None:
                (fixture.out / "beta" / "SKILL.md").unlink()

            def remove_manifest() -> None:
                (fixture.out / "manifest.json").unlink()

            def extra_skill_directory() -> None:
                (fixture.out / "gamma").mkdir()
                (fixture.out / "gamma" / "SKILL.md").write_bytes(built["beta/SKILL.md"])

            def empty_directory() -> None:
                (fixture.out / "gamma").mkdir()

            def extra_file_beside_a_document() -> None:
                (fixture.out / "beta" / "notes.md").write_text("x\n", encoding="utf-8")

            def document_replaced_by_a_link() -> None:
                (fixture.out / "beta" / "SKILL.md").unlink()
                (fixture.out / "beta" / "SKILL.md").symlink_to(fixture.out / "alpha" / "SKILL.md")

            for drift, message in (
                (edit_compiled, "beta/SKILL.md differs from a fresh compilation"),
                (edit_manifest, "manifest.json differs from a fresh compilation"),
                (remove_document, "beta/SKILL.md is missing"),
                (remove_manifest, "manifest.json is missing"),
                (extra_skill_directory, "gamma/SKILL.md is not part of the bundle"),
                (empty_directory, "gamma/ is not part of the bundle"),
                (extra_file_beside_a_document, "beta/notes.md is not part of the bundle"),
                (document_replaced_by_a_link, "beta/SKILL.md is not a regular file"),
            ):
                with self.subTest(drift=drift.__name__):
                    drift()
                    status, _stdout, stderr = fixture.check()
                    self.assertEqual(status, 1)
                    self.assertIn(f"error: {message}", stderr)
                    restore()

            # A skill dropped from the profile leaves a stale directory: --check reports
            # it and a build removes it.
            fixture.write_profile(catalog_entry("alpha"))
            status, _stdout, stderr = fixture.check()
            self.assertEqual(status, 1)
            self.assertIn("error: beta/SKILL.md is not part of the bundle", stderr)
            status, stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            self.assertIn("Removed stale skill directory beta.", stdout)
            self.assertEqual(set(tree(fixture.out)), {"manifest.json", "alpha/SKILL.md"})
            self.assertFalse((fixture.out / "beta").exists())
            self.assertEqual(fixture.check()[0], 0)

            # A build deletes only a stale skill document. Anything else stops it.
            built = tree(fixture.out)
            def extra_file_beside_the_remaining_document() -> None:
                (fixture.out / "alpha" / "notes.md").write_text("x\n", encoding="utf-8")

            for drift in (extra_file_beside_the_remaining_document, empty_directory):
                with self.subTest(build_refuses=drift.__name__):
                    drift()
                    before = tree(fixture.out)
                    status, _stdout, stderr = fixture.build()
                    self.assertEqual(status, 1)
                    self.assertIn("is not part of the bundle", stderr)
                    self.assertEqual(tree(fixture.out), before)
                    restore()

            # A directory the compiler did not write is never taken over.
            foreign = Path(directory) / "documents"
            foreign.mkdir()
            (foreign / "thesis.md").write_text("mine\n", encoding="utf-8")
            status, _stdout, stderr = run("--root", fixture.root, "--out", foreign)
            self.assertEqual(status, 1)
            self.assertIn("holds files but no bundle manifest", stderr)
            self.assertEqual(tree(foreign), {"thesis.md": b"mine\n"})
            (foreign / "thesis.md").unlink()
            self.assertEqual(run("--root", fixture.root, "--out", foreign)[0], 0)
            self.assertEqual(tree(foreign), tree(fixture.out))

    def test_help_names_every_option_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--help"], cwd=directory,
                capture_output=True, text=True, timeout=60, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for option in ("--root", "--profile", "--out", "--check", "--help"):
                self.assertIn(option, result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_compiler_imports_only_the_standard_library(self):
        source = SCRIPT.read_text(encoding="utf-8")
        imported = set(re.findall(r"^(?:from|import) ([a-z_]+)", source, re.MULTILINE))
        self.assertEqual(
            imported,
            {"__future__", "argparse", "hashlib", "json", "re", "subprocess", "sys",
             "dataclasses", "pathlib"},
        )
        self.assertTrue(imported - {"__future__"} <= set(sys.stdlib_module_names))


if __name__ == "__main__":
    unittest.main()
