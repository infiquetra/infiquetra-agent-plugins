"""Check the package as distributed, including its command and global listing cost."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_repo  # noqa: E402

PACKAGE = ROOT / "plugins/web-and-prototype"
CHECK = PACKAGE / "skills/prototype-spike/scripts/check_spike_brief.py"
BRIEF = """# [EXPLORATION] Task selection
QUESTION: Can users find their next task?
CORE VERB: Select
TIMEBOX: 45 minutes
THROWAWAY: true
KEEP IF: At least 4 of 5 users succeed
KILL IF: At most 3 of 5 users succeed
"""


class WebAndPrototypeTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.brief = self.directory / "BRIEF.md"
        self.brief.write_text(BRIEF)

    def invoke(self, *args):
        return subprocess.run([sys.executable, str(CHECK), *map(str, args)],
                              capture_output=True, text=True, check=False)

    def test_check_spike_brief_accepts_valid_numeric_keep_kill_brief(self):
        result = self.invoke(self.brief, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"valid": True, "errors": []})

    def test_check_spike_brief_rejects_missing_kill_threshold_or_non_throwaway(self):
        for old, new, field in (
            ("At most 3 of 5 users succeed", "too slow", "KILL IF"),
            ("At least 4 of 5 users succeed", "fast enough", "KEEP IF"),
            ("THROWAWAY: true", "THROWAWAY: false", "THROWAWAY"),
            ("KILL IF: At most 3 of 5 users succeed", "", "KILL IF"),
            ("[EXPLORATION]", "", "[EXPLORATION]"),
        ):
            with self.subTest(new=new):
                self.brief.write_text(BRIEF.replace(old, new))
                result = self.invoke(self.brief, "--json")
                self.assertEqual(result.returncode, 1)
                self.assertIn(field, " ".join(json.loads(result.stdout)["errors"]))

    def test_check_spike_brief_rejects_forbidden_prod_import(self):
        code = self.directory / "code"
        code.mkdir()
        source = code / "try_it.py"
        source.write_text("import json\nimport fixture\n")
        (code / "fixture.py").touch()
        client = code / "try_it.ts"
        client.write_text("import { draw } from './local';\n")
        args = (self.brief, "--code-dir", code, "--json")
        self.assertEqual(self.invoke(*args).returncode, 0)
        source.write_text("from production import service\n")
        client.write_text("import {\n draw \n} from '../production/view';\n")
        result = self.invoke(*args)
        self.assertEqual(result.returncode, 1)
        errors = json.loads(result.stdout)["errors"]
        self.assertEqual(len(errors), 2)
        self.assertIn("forbidden import production", " ".join(errors))
        self.assertIn("forbidden import ../production/view", " ".join(errors))

    def test_forbidden_reexport_after_apostrophe(self):
        client = self.directory / "view.tsx"
        for prefix, separator in (
            ("const label = `Don't leave`;", " "),
            ("const label = <p>Don't leave</p>;", "\n"),
        ):
            with self.subTest(prefix=prefix):
                client.write_text(prefix + separator + "export { view } from '../production/view';")
                result = self.invoke(self.brief, "--code-dir", self.directory, "--json")
                self.assertEqual(result.returncode, 1, result.stdout)
                errors = json.loads(result.stdout)["errors"]
                self.assertIn("forbidden import ../production/view", errors[0])

    def test_help_and_unreadable_inputs(self):
        result = self.invoke("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--code-dir", result.stdout)
        missing = self.directory / "missing"
        for args in ((), (missing,), (self.brief, "--code-dir", missing)):
            with self.subTest(args=args):
                self.assertEqual(self.invoke(*args).returncode, 2)

    def test_skill_size_description_and_attribution(self):
        skills = sorted((PACKAGE / "skills").iterdir())
        self.assertEqual([p.name for p in skills],
                         ["frontend-design", "modern-web-guidance", "prototype-spike"])
        for skill in skills:
            doc = (skill / "SKILL.md").read_text()
            self.assertLessEqual(len(doc.splitlines()), 220)
            desc = check_repo.read_frontmatter(doc)["description"]
            self.assertTrue(desc)
            self.assertLessEqual(len(desc), 250)
        notice = (PACKAGE / "NOTICE").read_text()
        for credit in ("GoogleChrome/modern-web-guidance", "2026_11_10-47b4c80e",
                       "gemini-frontend-design v1.0.0"):
            self.assertIn(credit, notice)

    def test_web_and_prototype_adds_zero_global_implicit_listing_chars(self):
        packages = check_repo.plugin_directories(ROOT)
        self.assertIn(PACKAGE, packages)

        def measured_size(included):
            measure_size = check_repo.implicit_listing_size
            with mock.patch.object(check_repo, "plugin_directories", return_value=included), \
                 mock.patch.object(check_repo, "implicit_listing_size",
                                   wraps=measure_size) as measure:
                self.assertEqual(check_repo.check_skill_frontmatter(ROOT), [])
                measure.assert_called_once()
                return measure_size(*measure.call_args.args)

        baseline = measured_size([p for p in packages if p != PACKAGE])
        self.assertGreater(baseline, 0)
        self.assertEqual(measured_size(packages) - baseline, 0)
