"""The Gemini Desktop bundle compiler and its 32-skill profile.

Standard library only. Every build goes to a temporary directory, so the
repository's own ``build/gemini-desktop`` output is never created or changed.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
    "verify": ("verify", "verify"),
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
DASH_TABLE = {ord(EM_DASH): "-", ord(EN_DASH): "-"}
SHELL_FENCES = {"bash", "sh", "shell", "zsh", "ksh", "console"}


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


def source_headings(lines: list[str]) -> list[tuple[int, str]]:
    """``(line number, title)`` of each heading outside a code fence, read the plain way."""
    found, fenced = [], False
    for number, line in enumerate(lines, 1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,6} ", line):
            found.append((number, line.lstrip("#").strip()))
    return found


def shell_lines(text: str) -> list[str]:
    """The lines of a document that sit inside a shell code fence."""
    found, language = [], None
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            language = None if language is not None else line.strip().strip("`").strip() or "-"
        elif language in SHELL_FENCES:
            found.append(line)
    return found


def without_trailing_rule(lines: list[str]) -> list[str]:
    lines = list(lines)
    while lines and (not lines[-1].strip() or lines[-1] == "---"):
        lines.pop()
    return lines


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
    def test_compiles_real_32_skill_profile_including_investigate_projection_and_manifest_digests(
        self,
    ):
        profile = json.loads(PROFILE.read_text(encoding="utf-8"))
        self.assertEqual(profile["schema_version"], "1")
        entries = {entry["name"]: entry for entry in profile["skills"]}
        self.assertEqual(len(profile["skills"]), 32)
        self.assertEqual(len(entries), 32)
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
            self.assertIn("32 skill document(s) for 32 profile entries (20 enabled)", stdout)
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

            too_long = set()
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

                    source_lines = len(source.read_text(encoding="utf-8").split("\n")) - 1
                    inlined = entries[name].get("inline_references", [])
                    if not inlined and source_lines + FOOTER_LINES > 350:
                        too_long.add(name)
                    trimmed = lines[-2].startswith("Trimmed at a heading to stay within 350 lines.")
                    shortened = lines[-2].startswith("Shortened to stay within 350 lines.")
                    self.assertEqual(trimmed or shortened, name in too_long)
                    self.assertEqual(trimmed, entries[name].get("projection") == "heading-trim")
                    self.assertEqual(shortened,
                                     entries[name].get("projection") == "omit-sections")
                    self.assertIn(
                        f"Compiled for Gemini Desktop from `plugins/{package}/skills/{skill}/"
                        "SKILL.md`", lines[-4] if name in too_long else lines[-2],
                    )

                    # In a shell fence a Connected Folder path is one word, even when
                    # the folder's own path holds a space.
                    for line in shell_lines(text):
                        if FOLDER not in line or line.lstrip().startswith("#"):
                            continue
                        spaced = line.rstrip("\\").replace(FOLDER, "/tmp/Connected Catalog")
                        for word in shlex.split(spaced):
                            if "Connected" in word:
                                self.assertIn("/tmp/Connected Catalog/plugins/", word, line)

            # Exactly the sources that cannot fit declare a projection.
            self.assertEqual(too_long, {"investigate", "wear-compose-m3", "playwright-cli"})
            self.assertEqual(
                {name for name, entry in entries.items() if "projection" in entry}, too_long
            )
            self.assertEqual(
                {name: entries[name]["projection"] for name in too_long},
                {"investigate": "heading-trim", "playwright-cli": "heading-trim",
                 "wear-compose-m3": "omit-sections"},
            )

            # heading-trim: the document is the source up to the last heading at or
            # before line 340, and the note names every heading from there on. The
            # expectation is derived from the source as it is today, so an edit to
            # the source moves the expectation with it.
            for name in ("investigate", "playwright-cli"):
                with self.subTest(heading_trim=name):
                    package, skill = {**ENABLED, **STANDBY}[name]
                    directory_name = f"plugins/{package}/skills/{skill}"
                    source = (ROOT / directory_name / "SKILL.md").read_text(encoding="utf-8")
                    source_lines = source.translate(DASH_TABLE).split("\n")[:-1]
                    found = source_headings(source_lines)
                    boundary = max(number for number, _title in found if number <= 340)
                    kept = without_trailing_rule(source_lines[:boundary - 1])
                    compiled = files[f"{name}/SKILL.md"].decode("utf-8").split("\n")[:-1]
                    self.assertEqual(compiled[:len(kept)], kept)
                    self.assertEqual(len(compiled), len(kept) + FOOTER_LINES + TRIM_NOTE_LINES)
                    omitted = [title for number, title in found if number >= boundary]
                    self.assertTrue(omitted)
                    self.assertEqual(
                        compiled[-1],
                        "Trimmed at a heading to stay within 350 lines. Sections left out: "
                        f"{'; '.join(omitted)}. Read them in `{FOLDER}/{directory_name}/"
                        "SKILL.md`.",
                    )

            # omit-sections: wear-compose-m3 keeps every heading and every line outside
            # the one named section, whose body becomes a pointer to the catalog file.
            directory_name = "plugins/vendor-android/skills/wear-compose-m3"
            source_lines = (ROOT / directory_name / "SKILL.md").read_text(
                encoding="utf-8").translate(DASH_TABLE).split("\n")[:-1]
            titles = entries["wear-compose-m3"]["omit_sections"]
            self.assertEqual(
                titles, ["Material 3 components in `androidx.wear.compose.material3.*`"])
            start = source_lines.index(f"#### {titles[0]}")
            end = next(index for index in range(start + 1, len(source_lines))
                       if re.match(r"#{1,4} ", source_lines[index]))
            pointer = ("Left out of this compiled skill to stay within 350 lines. Read this "
                       f"section in `{FOLDER}/{directory_name}/SKILL.md`.")
            wear = files["wear-compose-m3/SKILL.md"].decode("utf-8").split("\n")[:-1]
            expected = [*source_lines[:start + 1], "", pointer, "", *source_lines[end:]]
            self.assertEqual(wear[:len(expected)], expected)
            self.assertEqual(len(wear), len(expected) + FOOTER_LINES + TRIM_NOTE_LINES)
            self.assertEqual(
                wear[-1],
                "Shortened to stay within 350 lines. Each of these sections keeps its heading "
                f"and leaves out its body: {titles[0]}. Read them in `{FOLDER}/{directory_name}/"
                "SKILL.md`.",
            )
            self.assertEqual(
                [line for line in wear if line.startswith("#")],
                [line for line in source_lines[source_lines.index("---", 1):]
                 if line.startswith("#")],
            )
            # Every capability the skill sends its reader to is still in the document.
            capabilities = {
                number for line in wear for number in re.findall(r"Capability (\d)", line)
            }
            self.assertEqual(capabilities, {"1", "2", "3", "4"})
            for number in sorted(capabilities):
                self.assertEqual(
                    sum(line.startswith(f"### Capability {number}: ") for line in wear), 1
                )
            for line in (
                "6. **Always** check against the component guidance in Capability 3.",
                "**Mandatory**: Use this capability as a checklist against any component use. It",
                "   - \\[ \\] Use `TransformingLazyColumn` instead of `ScalingLazyColumn`.",
                "Verify the implementation against **Capability 3: Component guidance**.",
                "1. **Preserve spatial layouts versus lists:**",
                source_lines[-1],
            ):
                self.assertIn(line, wear)
            self.assertFalse(any(line.startswith("| `AlertDialog`") for line in wear))
            self.assertTrue(any(line.startswith("| `AmbientTickEffect`") for line in wear))

            # A command that names a catalog script runs from any project, with the
            # Connected Folder holding a space: plan's checker really starts.
            plan = files["plan/SKILL.md"].decode("utf-8").split("\n")
            command = f'python3 "{FOLDER}/plugins/plan/skills/plan/scripts/check_plan.py" --help'
            self.assertIn(command, plan)
            elsewhere = Path(directory) / "some project"
            elsewhere.mkdir()
            checkout = Path(directory) / "Connected Catalog"
            checkout.symlink_to(ROOT, target_is_directory=True)
            result = subprocess.run(
                command, shell=True, cwd=elsewhere, capture_output=True, text=True, timeout=60,
                check=False,
                env={**os.environ, "GEMINI_CONNECTED_FOLDER": str(checkout),
                     "PYTHONDONTWRITEBYTECODE": "1"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("usage:", result.stdout)

            # The three standby checkers are run from the catalog, not from a copy a
            # client installer would have put inside the project.
            for name in ("cdk-polyglot-lambda", "rust-ffi-determinism", "eval-corpus-hygiene"):
                with self.subTest(checker=name):
                    package, skill = STANDBY[name]
                    text = files[f"{name}/SKILL.md"].decode("utf-8")
                    self.assertNotIn(".agents/skills", text)
                    command = next(
                        line for line in text.split("\n") if line.startswith("python3 "))
                    script = shlex.split(command.rstrip("\\"))[1]
                    prefix = f"{FOLDER}/plugins/{package}/skills/{skill}/scripts/"
                    self.assertTrue(script.startswith(prefix), command)
                    self.assertTrue(command.startswith(f'python3 "{script}"'), command)
                    self.assertTrue((ROOT / script.removeprefix(FOLDER + "/")).is_file(), script)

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

    def test_the_compiled_verify_skill_carries_the_template_and_runs_from_another_directory(self):
        profile = json.loads(PROFILE.read_text(encoding="utf-8"))
        entry, = [row for row in profile["skills"] if row["name"] == "verify"]
        self.assertEqual(entry["inline_references"], ["references/outcome-receipt-template.md"])
        self.assertNotIn("projection", entry, "the whole skill and template fit")
        template = (PLUGINS / "verify/skills/verify/references/outcome-receipt-template.md")
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "bundle"
            status, _stdout, stderr = run("--out", out)
            self.assertEqual(status, 0, stderr)
            text = (out / "verify/SKILL.md").read_text(encoding="utf-8")
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertLessEqual(len(text.split("\n")) - 1, 350)
            self.assertLessEqual(manifest["total_enabled_chars"], 8000)
            for line in template.read_text(encoding="utf-8").translate(DASH_TABLE).split("\n"):
                if line.startswith("|") or "outcome-receipt.v1" in line:
                    self.assertIn(line, text)
            self.assertNotIn("CLAUDE_PLUGIN_ROOT", text)

            # The checker command, as a Gemini Desktop session would run it from its own folder.
            command = next(
                line for line in shell_lines(text) if "check_verify_receipt.py" in line)
            script = next(word for word in shlex.split(command.rstrip("\\"))
                          if word.endswith("check_verify_receipt.py"))
            self.assertTrue(script.startswith(f"{FOLDER}/plugins/verify/skills/verify/"), command)
            elsewhere = Path(directory) / "elsewhere"
            elsewhere.mkdir()
            ran = subprocess.run(
                [sys.executable, script.replace(FOLDER, str(ROOT)), "--help"],
                cwd=elsewhere, capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            self.assertIn("--repo", ran.stdout)

    def test_normalizes_em_dashes_rewrites_claude_plugin_root_and_fails_on_unprojected_over_350_lines(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory)
            (fixture.root / "plugins" / "other").mkdir()
            for package, skill in (("other", "helper"), ("other", "twin"), ("third", "twin")):
                fixture.skill(package, skill, skill_text(skill, "Helper.", ["# Helper"]))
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
                "Also ./plugins/demo/x and (./plugins/other/y).",
                "Left alone: plugins/not-a-package/x, ../plugins/demo/x, my-plugins/demo/x and",
                "https://github.com/example/catalog/blob/main/plugins/demo/README.md.",
                "",
                "A client installer would have put this at .agents/skills/demo/scripts/check.py,",
                "`./.agents/skills/demo/references/a.md` and .agents/skills/helper/scripts/h.py.",
                "Left alone: .agents/skills/twin/x (two packages hold it), .agents/skills/",
                "absent/x, .agents/skills/demo (no path), ~/.agents/skills/demo/x,",
                "$HOME/.agents/skills/demo/x and my.agents/skills/demo/x.",
                "",
                "```sh",
                "python3 .agents/skills/demo/scripts/check.py --json out",
                "python3 plugins/demo/skills/demo/scripts/check.py \\",
                "  --also ./plugins/other/tool.py plugins/other/b.py",
                "cat plugins/demo/skills/*/SKILL.md plugins/demo/$NAME/x; ls plugins/other",
                "PYTHONPATH=plugins/demo:plugins/other python3 -m tool --root=plugins/demo",
                "echo 'plugins/demo/a' \"plugins/demo/b c\" \"$(cat \"plugins/demo/d\")\"",
                "echo \\\"plugins/demo/e  # plugins/demo/f is a comment",
                "echo it\\'s plugins/demo/g",
                "echo \"see plugins/demo/h here\" 'and plugins/demo/i too' plugins/demo/j",
                "```",
                "",
                "```json",
                '{"path": "plugins/demo/x", "other": plugins/demo/y}',
                "```",
                "",
                "```",
                "plugins/demo/tree.txt",
                "```",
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
                f"Also {root}/x and ({FOLDER}/plugins/other/y).",
                "Left alone: plugins/not-a-package/x, ../plugins/demo/x, my-plugins/demo/x and",
                "https://github.com/example/catalog/blob/main/plugins/demo/README.md.",
                "",
                f"A client installer would have put this at {root}/skills/demo/scripts/check.py,",
                f"`{root}/skills/demo/references/a.md` and "
                f"{FOLDER}/plugins/other/skills/helper/scripts/h.py.",
                "Left alone: .agents/skills/twin/x (two packages hold it), .agents/skills/",
                "absent/x, .agents/skills/demo (no path), ~/.agents/skills/demo/x,",
                "$HOME/.agents/skills/demo/x and my.agents/skills/demo/x.",
                "",
                "```sh",
                f'python3 "{root}/skills/demo/scripts/check.py" --json out',
                f'python3 "{root}/skills/demo/scripts/check.py" \\',
                f'  --also "{FOLDER}/plugins/other/tool.py" "{FOLDER}/plugins/other/b.py"',
                f'cat "{root}/skills/"*/SKILL.md "{root}/"$NAME/x; ls "{FOLDER}/plugins/other"',
                f'PYTHONPATH="{root}":"{FOLDER}/plugins/other" python3 -m tool --root="{root}"',
                f"echo '{root}/a' \"{root}/b c\" \"$(cat \"{root}/d\")\"",
                f'echo \\""{root}/e"  # {root}/f is a comment',
                f'echo it\\\'s "{root}/g"',
                f"echo \"see {root}/h here\" 'and {root}/i too' \"{root}/j\"",
                "```",
                "",
                "```json",
                f'{{"path": "{root}/x", "other": {root}/y}}',
                "```",
                "",
                "```",
                f"{root}/tree.txt",
                "```",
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
                'profile entry does not declare a projection ("heading-trim" or "omit-sections")',
                stderr,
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
                 'projection must be "heading-trim" or "omit-sections" when present'),
                ("sections without their projection", [{**good, "omit_sections": ["Local"]}],
                 'omit_sections goes with "projection": "omit-sections", and each needs the other'),
                ("sections with the other projection",
                 [{**good, "projection": "heading-trim", "omit_sections": ["Local"]}],
                 'omit_sections goes with "projection": "omit-sections", and each needs the other'),
                ("projection without its sections", [{**good, "projection": "omit-sections"}],
                 'omit_sections goes with "projection": "omit-sections", and each needs the other'),
                ("no sections named",
                 [{**good, "projection": "omit-sections", "omit_sections": []}],
                 "omit_sections must be a non-empty list of heading titles"),
                ("sections not a list",
                 [{**good, "projection": "omit-sections", "omit_sections": "Local"}],
                 "omit_sections must be a non-empty list of heading titles"),
                ("a section title that is not text",
                 [{**good, "projection": "omit-sections", "omit_sections": [3]}],
                 "each omit_sections title must be one non-empty line"),
                ("a blank section title",
                 [{**good, "projection": "omit-sections", "omit_sections": [" "]}],
                 "each omit_sections title must be one non-empty line"),
                ("a repeated section title",
                 [{**good, "projection": "omit-sections", "omit_sections": ["Local", "Local"]}],
                 "omit_sections repeats a title"),
                ("external with sections", [{**external, "omit_sections": ["Local"]}],
                 "an external-gemini-only entry does not take omit_sections"),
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

    def test_shell_fence_paths_survive_a_connected_folder_with_spaces(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory)
            scripts = fixture.root / "plugins" / "demo" / "skills" / "demo" / "scripts"
            scripts.mkdir(parents=True)
            (scripts / "count.sh").write_text('printf "%s\\n" "$#"\n', encoding="utf-8")
            fixture.skill("demo", "demo", skill_text("demo", "Demo.", [
                "```bash",
                "sh .agents/skills/demo/scripts/count.sh plugins/demo ./plugins/demo/skills",
                "```",
                "~~~Shell title=example",
                "ls plugins/demo",
                "~~~",
                "```shellcheck",
                "ls plugins/demo",
                "```",
            ]))
            fixture.write_profile(catalog_entry("demo"))
            self.assertEqual(fixture.build()[0], 0)
            # The fence's language is its first word, whatever its case.
            self.assertEqual(fixture.compiled("demo").split("\n")[7:12], [
                "~~~Shell title=example", f'ls "{FOLDER}/plugins/demo"', "~~~",
                "```shellcheck", f"ls {FOLDER}/plugins/demo",
            ])
            command = fixture.compiled("demo").split("\n")[5]
            self.assertEqual(
                command,
                f'sh "{FOLDER}/plugins/demo/skills/demo/scripts/count.sh" "{FOLDER}/plugins/demo" '
                f'"{FOLDER}/plugins/demo/skills"',
            )
            # A real shell, with the catalog reached through a folder whose name holds
            # two spaces, finds the script and passes it exactly two arguments.
            checkout = Path(directory) / "My  Connected Folder"
            checkout.symlink_to(fixture.root, target_is_directory=True)
            result = subprocess.run(
                command, shell=True, cwd=directory, capture_output=True, text=True, timeout=60,
                check=False, env={**os.environ, "GEMINI_CONNECTED_FOLDER": str(checkout)},
            )
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "2\n", ""))
            unquoted = command.replace('"', "")
            broken = subprocess.run(
                unquoted, shell=True, cwd=directory, capture_output=True, text=True, timeout=60,
                check=False, env={**os.environ, "GEMINI_CONNECTED_FOLDER": str(checkout)},
            )
            self.assertNotEqual(broken.returncode, 0)

            # The entry's own skill is found in its own package even when another
            # package holds a skill of the same name.
            for package in ("demo", "third"):
                fixture.skill(package, "twin", skill_text("twin", "Twin.", [
                    "Run .agents/skills/twin/scripts/a.py, not .agents/skills/demo/scripts/b.py.",
                ]))
            fixture.write_profile(catalog_entry("twin", package="third"))
            self.assertEqual(fixture.build()[0], 0)
            self.assertEqual(
                fixture.compiled("twin").split("\n")[4],
                f"Run {FOLDER}/plugins/third/skills/twin/scripts/a.py, not "
                f"{FOLDER}/plugins/demo/skills/demo/scripts/b.py.",
            )

    def test_omit_sections_projection_keeps_headings_and_names_what_it_left_out(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory)

            def source(extra: int, tail: list[str] | None = None) -> list[str]:
                """A body whose section "Big table" holds ``extra`` rows."""
                return [
                    "# Demo",
                    "",
                    "## One",
                    "Always follow Three.",
                    "",
                    "## Two",
                    "Intro.",
                    "",
                    "### Big table",
                    "",
                    *[f"| row {number} |" for number in range(extra)],
                    "",
                    "#### Deeper",
                    "Deep line.",
                    "",
                    "### Small table",
                    "| kept |",
                    "",
                    "```text",
                    "## Big table",
                    "```",
                    "",
                    "## Three",
                    f"Rule {EM_DASH} three.",
                    *(tail or []),
                ]

            def rebuild(body: list[str], **more: object) -> tuple[int, str]:
                fixture.skill("demo", "demo", skill_text("demo", "Demo.", body))
                fixture.write_profile(catalog_entry("demo", **more))
                status, _stdout, stderr = fixture.build()
                return status, stderr

            pointer = ("Left out of this compiled skill to stay within 350 lines. Read this "
                       f"section in `{FOLDER}/plugins/demo/skills/demo/SKILL.md`.")
            projection = {"projection": "omit-sections", "omit_sections": ["Big table"]}

            # Over the limit: the named section keeps its heading and loses its body,
            # down to the next heading of the same or a higher level. Its subsection
            # goes with it; the heading-like line inside the code fence is not a match.
            status, stderr = rebuild(source(400), **projection)
            self.assertEqual(status, 0, stderr)
            self.assertEqual(fixture.compiled("demo").split("\n")[4:-1], [
                "# Demo",
                "",
                "## One",
                "Always follow Three.",
                "",
                "## Two",
                "Intro.",
                "",
                "### Big table",
                "",
                pointer,
                "",
                "### Small table",
                "| kept |",
                "",
                "```text",
                "## Big table",
                "```",
                "",
                "## Three",
                "Rule - three.",
                "",
                "---",
                "",
                "Compiled for Gemini Desktop from `plugins/demo/skills/demo/SKILL.md` in the "
                f"infiquetra-agent-plugins catalog. `{FOLDER}` stands for the Connected Folder "
                "that holds a checkout of that repository. A path this skill gives relative to "
                "its own directory, such as `references/` or `scripts/`, is under "
                f"`{FOLDER}/plugins/demo/skills/demo/`.",
                "",
                "Shortened to stay within 350 lines. Each of these sections keeps its heading "
                f"and leaves out its body: Big table. Read them in `{FOLDER}/plugins/demo/skills/"
                "demo/SKILL.md`.",
            ])

            # Under the limit the projection changes nothing.
            status, stderr = rebuild(source(10), **projection)
            self.assertEqual(status, 0, stderr)
            self.assertIn("| row 9 |", fixture.compiled("demo"))
            self.assertNotIn("Left out of this compiled skill", fixture.compiled("demo"))
            self.assertNotIn("Shortened to stay", fixture.compiled("demo"))

            # Several sections, one of them the last in the document, and a title that
            # holds a dash the compiler turns into a hyphen.
            status, stderr = rebuild(
                [*source(400), "", f"## Four {EN_DASH} last", *["Last."] * 30],
                projection="omit-sections",
                omit_sections=[f"Four {EN_DASH} last", "Small table", "Big table"],
            )
            self.assertEqual(status, 0, stderr)
            compiled = fixture.compiled("demo").split("\n")[:-1]
            self.assertEqual(compiled[12:24], [
                "### Big table", "", pointer, "",
                "### Small table", "", pointer, "",
                "## Three", "Rule - three.", "", "## Four - last",
            ])
            self.assertEqual(compiled[24:29], ["", pointer, "", "---", ""])
            self.assertTrue(compiled[-1].endswith(
                "leaves out its body: Four - last; Small table; Big table. Read them in "
                f"`{FOLDER}/plugins/demo/skills/demo/SKILL.md`."
            ))
            self.assertNotIn("Last.", compiled)

            # The function on its own, so the exact lines are pinned: a section in the
            # middle keeps a blank line before the next heading, the last section ends
            # on the pointer.
            document = ["# A", "a", "## B", "b1", "b2", "### C", "c", "## D", "d"]
            self.assertEqual(
                COMPILER.omit_sections(document, 0, ("B",), "P", "sample"),
                ["# A", "a", "## B", "", "P", "", "## D", "d"],
            )
            self.assertEqual(
                COMPILER.omit_sections(document, 0, ("D", "C"), "P", "sample"),
                ["# A", "a", "## B", "b1", "b2", "### C", "", "P", "", "## D", "", "P"],
            )
            self.assertEqual(
                COMPILER.omit_sections(document, 0, ("A",), "P", "sample"), ["# A", "", "P"])
            self.assertEqual(document,
                             ["# A", "a", "## B", "b1", "b2", "### C", "c", "## D", "d"])

            # A name that matches no heading, or more than one, or sits inside another
            # named section, stops the build. So does a result that is still too long.
            for label, body, sections, message in (
                ("no such heading", source(400), ["Bigger table"],
                 "omit_sections names the section 'Bigger table', which 0 headings match. It "
                 "must match exactly one"),
                ("two such headings", [*source(400), "", "### Big table", "More."], ["Big table"],
                 "omit_sections names the section 'Big table', which 2 headings match. It must "
                 "match exactly one"),
                ("a section inside another", source(400), ["Deeper", "Big table"],
                 "omit_sections names 'Deeper', which is inside the section 'Big table' that is "
                 "already left out"),
                ("a section inside another, other order", source(400), ["Two", "Small table"],
                 "omit_sections names 'Small table', which is inside the section 'Two' that is "
                 "already left out"),
                ("still too long", source(400), ["Small table"],
                 "skill demo: compiles to 430 lines, over the 350-line limit, after leaving out "
                 "the sections its profile entry names"),
            ):
                with self.subTest(refused=label):
                    before = tree(fixture.out)
                    status, stderr = rebuild(
                        body, projection="omit-sections", omit_sections=sections)
                    self.assertEqual(status, 1)
                    self.assertIn(f"skill demo: {message}" if "skill demo" not in message
                                  else message, stderr)
                    self.assertEqual(tree(fixture.out), before)

    def test_reads_only_link_free_files_inside_the_declared_skill(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory)
            outside = Path(directory) / "outside"
            (outside / "references").mkdir(parents=True)
            (outside / "references" / "guide.md").write_text("SECRET GUIDE\n", encoding="utf-8")
            (outside / "SKILL.md").write_text(
                skill_text("demo", "Outside.", ["SECRET SKILL"]), encoding="utf-8")
            skill = fixture.root / "plugins" / "demo" / "skills" / "demo"

            def fresh(reference: bool = True) -> None:
                for path in sorted((fixture.root / "plugins").rglob("*"), reverse=True):
                    if path.is_dir() and not path.is_symlink():
                        path.rmdir()
                    else:
                        path.unlink()
                fixture.skill("demo", "demo", skill_text("demo", "Demo.", ["# Demo"]))
                if reference:
                    (skill / "references").mkdir()
                    (skill / "references" / "guide.md").write_text("Guide.\n", encoding="utf-8")
                fixture.write_profile(
                    catalog_entry("demo", inline_references=["references/guide.md"]))

            fresh()
            self.assertEqual(fixture.build()[0], 0)
            self.assertIn("Guide.", fixture.compiled("demo"))
            built = tree(fixture.out)

            def reference_directory_is_a_link() -> str:
                fresh(reference=False)
                (skill / "references").symlink_to(outside / "references", target_is_directory=True)
                return "plugins/demo/skills/demo/references"

            def reference_is_a_link() -> str:
                fresh()
                (skill / "references" / "guide.md").unlink()
                (skill / "references" / "guide.md").symlink_to(outside / "references" / "guide.md")
                return "plugins/demo/skills/demo/references/guide.md"

            def reference_is_a_link_that_stays_inside() -> str:
                fresh()
                (skill / "references" / "real.md").write_text("Real.\n", encoding="utf-8")
                (skill / "references" / "guide.md").unlink()
                (skill / "references" / "guide.md").symlink_to("real.md")
                return "plugins/demo/skills/demo/references/guide.md"

            def skill_directory_is_a_link() -> str:
                fresh()
                moved = Path(directory) / "moved"
                if moved.exists():
                    for path in sorted(moved.rglob("*"), reverse=True):
                        path.rmdir() if path.is_dir() else path.unlink()
                    moved.rmdir()
                skill.rename(moved)
                skill.symlink_to(moved, target_is_directory=True)
                return "plugins/demo/skills/demo"

            def skills_directory_is_a_link() -> str:
                fresh()
                moved = Path(directory) / "moved-skills"
                if moved.exists():
                    for path in sorted(moved.rglob("*"), reverse=True):
                        path.rmdir() if path.is_dir() else path.unlink()
                    moved.rmdir()
                skill.parent.rename(moved)
                skill.parent.symlink_to(moved, target_is_directory=True)
                return "plugins/demo/skills"

            def skill_document_is_a_link() -> str:
                fresh()
                (skill / "SKILL.md").unlink()
                (skill / "SKILL.md").symlink_to(outside / "SKILL.md")
                return "plugins/demo/skills/demo/SKILL.md"

            for arrange in (
                reference_directory_is_a_link, reference_is_a_link,
                reference_is_a_link_that_stays_inside, skill_directory_is_a_link,
                skills_directory_is_a_link, skill_document_is_a_link,
            ):
                with self.subTest(link=arrange.__name__):
                    link = arrange()
                    status, _stdout, stderr = fixture.build()
                    self.assertEqual(status, 1)
                    self.assertIn(f"is reached through the symbolic link {link}, so it may lie "
                                  "outside plugins/demo/skills/demo", stderr)
                    self.assertEqual(tree(fixture.out), built)
                    self.assertNotIn(b"SECRET", b"".join(tree(fixture.out).values()))

            # The second guard: a link-free path whose real location is not under the
            # directory it has to stay in.
            fresh()
            other = fixture.skill("other", "other", skill_text("other", "Other.", ["# Other"]))
            text, payload = COMPILER._read_text(other, fixture.root, other.parent, "sample")
            self.assertEqual((text, payload), (other.read_text(encoding="utf-8"),
                                               other.read_bytes()))
            with self.assertRaises(COMPILER.BuildError) as raised:
                COMPILER._read_text(other, fixture.root, skill, "sample")
            self.assertEqual(
                str(raised.exception),
                "sample: plugins/other/skills/other/SKILL.md resolves outside "
                "plugins/demo/skills/demo",
            )
            with self.assertRaises(COMPILER.BuildError) as raised:
                COMPILER._read_text(skill / "references", fixture.root, skill, "sample")
            self.assertIn("plugins/demo/skills/demo/references is not a regular file",
                          str(raised.exception))

    def test_build_touches_only_what_its_manifest_records_and_never_writes_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory)
            alpha = fixture.skill("demo", "alpha", skill_text("alpha", "First.", ["# Alpha"]))
            fixture.skill("demo", "beta", skill_text("beta", "Second.", ["# Beta"]))
            fixture.skill("demo", "gamma", skill_text("gamma", "Third.", ["# Gamma"]))
            both = (catalog_entry("alpha"), catalog_entry("beta"))
            fixture.write_profile(*both)
            self.assertEqual(fixture.build()[0], 0)
            built = tree(fixture.out)

            # A locally written skill the manifest never recorded is not the
            # compiler's to delete, even when it looks exactly like a stale one and
            # the same build has a recorded stale directory to remove.
            draft = fixture.out / "my-local-draft" / "SKILL.md"
            draft.parent.mkdir()
            draft.write_text("A local draft the compiler has never owned.\n", encoding="utf-8")
            for entries in (both, (catalog_entry("alpha"),)):
                with self.subTest(unrecorded_directory=len(entries)):
                    fixture.write_profile(*entries)
                    before = tree(fixture.out)
                    status, stdout, stderr = fixture.build()
                    self.assertEqual(status, 1)
                    self.assertNotIn("Removed", stdout)
                    self.assertIn(
                        f"{draft} is not part of the bundle, and the manifest in {fixture.out} "
                        "does not record it, so this compiler will neither delete nor overwrite "
                        "it.", stderr,
                    )
                    self.assertEqual(tree(fixture.out), before)
                    self.assertEqual(draft.read_text(encoding="utf-8"),
                                     "A local draft the compiler has never owned.\n")
            # Once the draft is moved away, the recorded stale directory is removed.
            draft.rename(Path(directory) / "draft.md")
            draft.parent.rmdir()
            status, stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            self.assertIn("Removed stale skill directory beta.", stdout)
            self.assertEqual(set(tree(fixture.out)), {"manifest.json", "alpha/SKILL.md"})

            # A skill newly added to the profile does not overwrite a local file that
            # already has its name, unless that file is byte for byte the new document.
            fixture.write_profile(catalog_entry("alpha"), catalog_entry("gamma"))
            local = fixture.out / "gamma" / "SKILL.md"
            local.parent.mkdir()
            local.write_text("My own gamma.\n", encoding="utf-8")
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 1)
            self.assertIn(f"{local} is not part of the bundle", stderr)
            self.assertEqual(local.read_text(encoding="utf-8"), "My own gamma.\n")
            expected = COMPILER.build(fixture.root, fixture.profile)
            local.write_bytes(expected["gamma/SKILL.md"])
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            self.assertEqual(fixture.check()[0], 0)

            # What the manifest records is read narrowly: a record grants one
            # <name>/SKILL.md, and only when its path is built from its own name.
            (fixture.out / "manifest.json").write_text(json.dumps({"skills": [
                {"name": "alpha", "path": "alpha/SKILL.md"},
                {"name": "outside", "path": None},
                {"name": "gamma", "path": "alpha/SKILL.md"},
                {"name": "x", "path": "../x/SKILL.md"},
                {"name": "..", "path": "../SKILL.md"},
                {"name": "beta", "path": "beta/notes.md"},
                {"name": "Beta", "path": "Beta/SKILL.md"},
                {"path": "delta/SKILL.md"},
                "epsilon/SKILL.md",
            ]}), encoding="utf-8")
            self.assertEqual(COMPILER._owned_documents(fixture.out), {"alpha/SKILL.md"})
            for text in ("[]", "{}", '{"skills": {}}', "{not json"):
                (fixture.out / "manifest.json").write_text(text, encoding="utf-8")
                self.assertIsNone(COMPILER._owned_documents(fixture.out))
            (fixture.out / "manifest.json").unlink()
            self.assertIsNone(COMPILER._owned_documents(fixture.out))

            # With no manifest, files that are exactly what this build would write are
            # accepted (a build that was cut short left them). One that differs is not.
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            self.assertEqual(fixture.check()[0], 0)
            (fixture.out / "manifest.json").unlink()
            (fixture.out / "gamma" / "SKILL.md").write_text("Edited.\n", encoding="utf-8")
            before = tree(fixture.out)
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 1)
            self.assertIn("holds files but no bundle manifest", stderr)
            self.assertEqual(tree(fixture.out), before)
            (fixture.out / "gamma" / "SKILL.md").write_bytes(expected["gamma/SKILL.md"])
            copy = Path(directory) / "copy-of-gamma.md"
            copy.write_bytes(expected["gamma/SKILL.md"])
            (fixture.out / "gamma" / "SKILL.md").unlink()
            (fixture.out / "gamma" / "SKILL.md").symlink_to(copy)
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 1)
            self.assertIn("holds files but no bundle manifest", stderr)
            self.assertTrue((fixture.out / "gamma" / "SKILL.md").is_symlink())
            (fixture.out / "gamma" / "SKILL.md").unlink()
            self.assertEqual(fixture.build()[0], 0)

            # A manifest that is a link to a file elsewhere records nothing.
            kept = Path(directory) / "kept-manifest.json"
            kept.write_bytes((fixture.out / "manifest.json").read_bytes())
            (fixture.out / "manifest.json").unlink()
            (fixture.out / "manifest.json").symlink_to(kept)
            self.assertIsNone(COMPILER._owned_documents(fixture.out))
            alpha.write_text(skill_text("alpha", "First.", ["# Alpha", "", "Changed."]),
                             encoding="utf-8")
            before = kept.read_bytes()
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 1)
            self.assertIn("holds files but no bundle manifest", stderr)
            self.assertEqual(kept.read_bytes(), before)
            self.assertNotIn("Changed.", fixture.compiled("alpha"))
            alpha.write_text(skill_text("alpha", "First.", ["# Alpha"]), encoding="utf-8")
            (fixture.out / "manifest.json").unlink()
            self.assertEqual(fixture.build()[0], 0)

            # A skill directory replaced by a link to somewhere else is not followed.
            elsewhere = Path(directory) / "elsewhere"
            elsewhere.mkdir()
            (elsewhere / "SKILL.md").write_text("Not the compiler's.\n", encoding="utf-8")
            (fixture.out / "gamma" / "SKILL.md").unlink()
            (fixture.out / "gamma").rmdir()
            (fixture.out / "gamma").symlink_to(elsewhere, target_is_directory=True)
            status, _stdout, stderr = fixture.build()
            self.assertEqual(status, 1)
            self.assertIn(f"{fixture.out / 'gamma'} is not part of the bundle", stderr)
            self.assertEqual((elsewhere / "SKILL.md").read_text(encoding="utf-8"),
                             "Not the compiler's.\n")
            (fixture.out / "gamma").unlink()

            # Hard-linked copies outside the output directory keep their bytes: the
            # build replaces each file, it does not write into the one already there.
            fixture.write_profile(*both)
            for path in sorted(fixture.out.rglob("*"), reverse=True):
                path.rmdir() if path.is_dir() else path.unlink()
            self.assertEqual(fixture.build()[0], 0)
            self.assertEqual(tree(fixture.out), built)
            backup = Path(directory) / "backup"
            backup.mkdir()
            for relative in built:
                os.link(fixture.out / relative, backup / relative.replace("/", "-"))
            alpha.write_text(skill_text("alpha", "First, revised.", ["# Alpha", "", "New rule."]),
                             encoding="utf-8")
            fixture.write_profile(catalog_entry("alpha"))
            with mock.patch.object(Path, "write_bytes", side_effect=AssertionError("in place")), \
                    mock.patch.object(Path, "write_text", side_effect=AssertionError("in place")):
                status, stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            self.assertIn("Removed stale skill directory beta.", stdout)
            rebuilt = tree(fixture.out)
            self.assertIn(b"New rule.", rebuilt["alpha/SKILL.md"])
            self.assertNotEqual(rebuilt["manifest.json"], built["manifest.json"])
            self.assertEqual(
                {path.name: path.read_bytes() for path in backup.iterdir()},
                {relative.replace("/", "-"): payload for relative, payload in built.items()},
            )
            for relative in rebuilt:
                self.assertEqual((fixture.out / relative).stat().st_nlink, 1, relative)
            self.assertEqual(fixture.check()[0], 0)

            # New files and directories get the modes the umask gives, on a first
            # build and on a rebuild alike.
            for mask, file_mode, directory_mode in ((0o022, 0o644, 0o755), (0o027, 0o640, 0o750)):
                with self.subTest(umask=oct(mask)):
                    target = Path(directory) / f"modes-{mask}"
                    previous = os.umask(mask)
                    try:
                        self.assertEqual(run("--root", fixture.root, "--out", target)[0], 0)
                        first = {path: path.stat().st_mode & 0o777
                                 for path in [target, *sorted(target.rglob("*"))]}
                        alpha.write_text(alpha.read_text(encoding="utf-8") + "More.\n",
                                         encoding="utf-8")
                        self.assertEqual(run("--root", fixture.root, "--out", target)[0], 0)
                    finally:
                        os.umask(previous)
                    second = {path: path.stat().st_mode & 0o777
                              for path in [target, *sorted(target.rglob("*"))]}
                    self.assertEqual(first, second)
                    self.assertEqual(
                        second,
                        {target: directory_mode, target / "alpha": directory_mode,
                         target / "alpha" / "SKILL.md": file_mode,
                         target / "manifest.json": file_mode},
                    )

    def test_interrupted_build_can_be_run_again_without_cleaning_up(self):
        class Interrupted(BaseException):
            """Stands in for the process being stopped part-way."""

        def interrupt_at(call: int):
            """Patch ``os.replace`` to stop the build on its ``call``-th use."""
            real, count = os.replace, [0]

            def replace(source, target):
                count[0] += 1
                if count[0] == call:
                    raise Interrupted
                return real(source, target)

            return mock.patch.object(COMPILER.os, "replace", replace), count

        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory)
            alpha = fixture.skill("demo", "alpha", skill_text("alpha", "First.", ["# Alpha"]))
            fixture.skill("demo", "beta", skill_text("beta", "Second.", ["# Beta"]))
            fixture.skill("demo", "gamma", skill_text("gamma", "Third.", ["# Gamma"]))
            fixture.write_profile(catalog_entry("alpha"), catalog_entry("beta"))
            reference = Path(directory) / "reference"
            self.assertEqual(run("--root", fixture.root, "--out", reference)[0], 0)
            first = tree(reference)
            parent = fixture.out.parent
            beside = sorted(path.name for path in parent.iterdir())

            def debris() -> list[str]:
                return [path.name for path in parent.iterdir() if path.name not in beside] + [
                    path.name for path in fixture.out.rglob("*") if path.name.endswith(".tmp")
                ] if fixture.out.exists() else [
                    path.name for path in parent.iterdir() if path.name not in beside
                ]

            # A first build: three files renamed inside the staging directory, then the
            # staging directory renamed onto the output directory. Stopped at any of
            # the four, the output directory holds nothing, nothing is left beside it,
            # and the next run succeeds with no cleaning up.
            for existing in (False, True):
                for call in (1, 2, 3, 4):
                    with self.subTest(first_build_stopped_at=call, output_exists=existing):
                        if existing:
                            fixture.out.mkdir()
                        patch, count = interrupt_at(call)
                        with patch, self.assertRaises(Interrupted):
                            fixture.build()
                        self.assertEqual(count[0], call)
                        self.assertEqual(tree(fixture.out) if fixture.out.exists() else {}, {})
                        self.assertEqual(debris(), ["out"] if fixture.out.exists() else [])
                        status, _stdout, stderr = fixture.build()
                        self.assertEqual(status, 0, stderr)
                        self.assertEqual(tree(fixture.out), first)
                        self.assertEqual(fixture.check()[0], 0)
                        for path in sorted(fixture.out.rglob("*"), reverse=True):
                            path.rmdir() if path.is_dir() else path.unlink()
                        fixture.out.rmdir()
            patch, count = interrupt_at(99)
            with patch:
                self.assertEqual(fixture.build()[0], 0)
            self.assertEqual(count[0], 4)

            # A rebuild that changes one document, adds one and drops one: two
            # documents renamed into place, then the manifest. Stopped at any of the
            # three, the manifest that is there is still the earlier one, no temporary
            # file is left, and the next run finishes the job.
            beside = sorted(path.name for path in parent.iterdir())
            changed = skill_text("alpha", "First.", ["# Alpha", "", "A new rule."])
            for call in (1, 2, 3):
                with self.subTest(rebuild_stopped_at=call):
                    alpha.write_text(skill_text("alpha", "First.", ["# Alpha"]), encoding="utf-8")
                    fixture.write_profile(catalog_entry("alpha"), catalog_entry("beta"))
                    for path in sorted(fixture.out.rglob("*"), reverse=True):
                        path.rmdir() if path.is_dir() else path.unlink()
                    self.assertEqual(fixture.build()[0], 0)
                    self.assertEqual(tree(fixture.out), first)

                    alpha.write_text(changed, encoding="utf-8")
                    fixture.write_profile(catalog_entry("alpha"), catalog_entry("gamma"))
                    patch, count = interrupt_at(call)
                    with patch, self.assertRaises(Interrupted):
                        fixture.build()
                    partial = tree(fixture.out)
                    self.assertEqual(partial["manifest.json"], first["manifest.json"])
                    self.assertEqual(debris(), [])
                    self.assertEqual("gamma/SKILL.md" in partial, call == 3)
                    self.assertEqual("beta/SKILL.md" in partial, call < 3)
                    self.assertEqual(b"A new rule." in partial["alpha/SKILL.md"], call > 1)
                    self.assertEqual(fixture.check()[0], 1)

                    status, stdout, stderr = fixture.build()
                    self.assertEqual(status, 0, stderr)
                    self.assertEqual("Removed stale skill directory beta." in stdout, call < 3)
                    self.assertEqual(
                        set(tree(fixture.out)),
                        {"manifest.json", "alpha/SKILL.md", "gamma/SKILL.md"},
                    )
                    self.assertEqual(fixture.check()[0], 0)

            # A build stopped between removing a stale document and removing its
            # directory leaves an empty recorded directory, which the next run removes.
            alpha.write_text(skill_text("alpha", "First.", ["# Alpha"]), encoding="utf-8")
            fixture.write_profile(catalog_entry("alpha"), catalog_entry("beta"))
            for path in sorted(fixture.out.rglob("*"), reverse=True):
                path.rmdir() if path.is_dir() else path.unlink()
            self.assertEqual(fixture.build()[0], 0)
            fixture.write_profile(catalog_entry("alpha"))
            (fixture.out / "beta" / "SKILL.md").unlink()
            status, stdout, stderr = fixture.build()
            self.assertEqual(status, 0, stderr)
            self.assertIn("Removed stale skill directory beta.", stdout)
            self.assertFalse((fixture.out / "beta").exists())
            self.assertEqual(fixture.check()[0], 0)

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
            {"__future__", "argparse", "hashlib", "json", "os", "re", "shutil", "subprocess",
             "sys", "tempfile", "dataclasses", "pathlib"},
        )
        self.assertTrue(imported - {"__future__"} <= set(sys.stdlib_module_names))


if __name__ == "__main__":
    unittest.main()
