"""Exercise the evaluation split checker through its packaged command line."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_repo  # noqa: E402
import port_config  # noqa: E402

PACKAGE = ROOT / "plugins/eval-driven-dev"
CHECKER = PACKAGE / "skills/eval-corpus-hygiene/scripts/check_eval_split.py"


def cases(start, count):
    return [
        {"id": f"case-{i}", "prompt": f"Check item {i}", "expected": False}
        for i in range(start, start + count)
    ]


class EvalDrivenDevTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dev = directory / "dev.jsonl"
        self.held = directory / "held_out.jsonl"

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-I", str(CHECKER), *args],
            text=True,
            capture_output=True,
            timeout=10,
        )

    def write_splits(self, dev, held):
        for path, rows in ((self.dev, dev), (self.held, held)):
            path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")

    def report(self, code, *args):
        result = self.run_cli("--dev", self.dev, "--held-out", self.held, "--json", *args)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def test_check_eval_split_rejects_id_or_prompt_leakage_between_dev_and_held_out(self):
        dev, held = cases(0, 7), cases(7, 3)
        dev[1]["case_id"] = dev[0]["id"]
        held[0]["case_id"] = dev[-1]["id"]
        held[1]["id"] = held[0]["id"]
        dev[0]["prompt"] = "  Straße\n Item   ONE "
        held[1]["messages"] = [
            {"role": "user", "content": [{"type": "input_text", "text": "STRASSE item one"}]}
        ]
        held[2]["input"] = "  CHECK    ITEM  4 "
        self.write_splits(dev, held)
        findings = self.report(1)["findings"]
        self.assertCountEqual(
            [(f["rule_id"], f["split"], f["record"]) for f in findings],
            [
                ("LEAK_CASE_ID", "dev", 2),
                ("LEAK_CASE_ID", "held_out", 1),
                ("LEAK_CASE_ID", "held_out", 2),
                ("LEAK_PROMPT_HASH", "held_out", 2),
                ("LEAK_PROMPT_HASH", "held_out", 3),
            ],
        )

    def test_check_eval_split_rejects_pii_email_phone_ssn_or_secret_in_world_fixture(self):
        sensitive = [
            "placeholder@example.invalid",
            "(202) 555-0109",
            "000-00-0000",
            "sk-" + "inert" * 8,
            "ghp_" + "x" * 36,
            "AKIA" + "0123456789ABCDEF",
            "AIza" + "x" * 35,
            "-----BEGIN " + "RSA PRIVATE KEY-----",
        ]
        dev, held = cases(0, 18), cases(18, 8)
        for case, value in zip(held, sensitive, strict=True):
            case["world_fixture"] = {"tools": [None, {"payload": value}]}
        dev[0]["fixture_payload"] = json.dumps({"identity": sensitive[0]})
        self.write_splits(dev, held)
        findings = self.report(1)["findings"]
        self.assertCountEqual(
            [(f["rule_id"], f["split"], f["record"]) for f in findings],
            [("FIXTURE_PII_OR_SECRET", "dev", 1)]
            + [("FIXTURE_PII_OR_SECRET", "held_out", i) for i in range(1, 9)],
        )
        for value in sensitive:
            self.assertNotIn(value, json.dumps(findings))

    def test_check_eval_split_passes_clean_70_30_jsonl_corpus(self):
        dev, held = cases(0, 7), cases(7, 3)
        dev[0]["expected"] = 0
        dev[1]["world_fixture"] = {"tenant": "synthetic-north", "events": []}
        held[0]["rubric"] = ["Requires a short answer"]
        del held[0]["expected"]
        self.write_splits(dev, held)
        self.assertEqual(self.report(0), {"counts": {"dev": 7, "held_out": 3}, "findings": []})

    def test_check_eval_split_small_corpus_integer_rounding_and_custom_ratio(self):
        self.dev.write_text(json.dumps({"cases": cases(0, 1)}, indent=2), encoding="utf-8")
        self.held.write_text(json.dumps(cases(1, 2), indent=2), encoding="utf-8")
        self.assertEqual(
            [f["rule_id"] for f in self.report(1)["findings"]], ["SPLIT_RATIO_OUT_OF_BOUNDS"]
        )
        self.assertEqual(self.report(0, "--allow-custom-ratio", "0.33")["findings"], [])
        self.write_splits(cases(0, 2), cases(2, 3))
        self.assertEqual(self.report(1)["findings"][0]["rule_id"], "SPLIT_RATIO_OUT_OF_BOUNDS")
        self.write_splits(cases(0, 3), cases(3, 2))
        self.assertEqual(self.report(0)["findings"], [])
        for dev_count in (13, 15):
            self.write_splits(cases(0, dev_count), cases(dev_count, 20 - dev_count))
            self.assertEqual(self.report(0)["findings"], [])  # inclusive 0.65 and 0.75

    def test_check_eval_split_custom_ratio_requires_explicit_value(self):
        self.write_splits(cases(0, 7), cases(7, 3))
        for args in ([], ["0"], ["1"], ["-0.1"], ["1.1"], ["NaN"], ["inf"], ["text"]):
            with self.subTest(args=args):
                result = self.run_cli(
                    "--dev", self.dev, "--held-out", self.held, "--allow-custom-ratio", *args
                )
                self.assertEqual(result.returncode, 2, result)
                self.assertIn("--allow-custom-ratio", result.stderr)

    def test_check_eval_split_rejects_missing_oracle_and_malformed_jsonl(self):
        self.dev.write_text('{"id":"empty","rubric":[" "]}\n\n{\n42\n{"oracle":"ok"}')
        self.held.write_text('{"cases":[]}')
        findings = self.report(1)["findings"]
        self.assertCountEqual(
            [(f["rule_id"], f["split"], f["record"]) for f in findings],
            [
                ("MISSING_ORACLE", "dev", 1),
                ("MALFORMED_RECORD", "dev", 3),
                ("MALFORMED_RECORD", "dev", 4),
                ("SPLIT_EMPTY", "held_out", None),
            ],
        )
        self.dev.write_text("\n")
        self.assertEqual([f["rule_id"] for f in self.report(1)["findings"]], ["SPLIT_EMPTY"] * 2)
        self.held.unlink()
        missing = self.run_cli("--dev", self.dev, "--held-out", self.held)
        self.assertEqual(missing.returncode, 2)
        self.assertNotIn("Traceback", missing.stderr)

    def test_eval_driven_dev_port_descriptor_and_zero_global_chars(self):
        cfg = port_config.load(PACKAGE.name, ROOT)
        self.assertTrue(cfg.is_authored)
        self.assertEqual(cfg.installation_scope, "repo")
        self.assertEqual(set(cfg.installation_tiers), {"full"})
        self.assertCountEqual(
            cfg.target_repos,
            [
                "infiquetra/eval-foundry",
                "infiquetra/campps-eval-corpus",
                "infiquetra/argus-eval-corpus",
                "infiquetra/pip-eval-corpus",
                "infiquetra/teacher-agent",
                "infiquetra/argus",
                "infiquetra/voice-forge",
                "infiquetra/ai-research-lab",
                "infiquetra/saga-review-corpus",
            ],
        )
        self.assertEqual(cfg.assessment.entrypoints, (str(CHECKER.relative_to(PACKAGE)),))
        self.assertFalse(cfg.explicit_only_skills)
        self.assertCountEqual(
            cfg.assessment.skill_units, ["skills/eval-corpus-hygiene", "skills/model-routing-sweep"]
        )
        with (
            patch.object(check_repo, "plugin_directories", return_value=[PACKAGE]),
            patch.object(
                check_repo, "implicit_listing_size", wraps=check_repo.implicit_listing_size
            ) as measure,
        ):
            self.assertEqual(check_repo.check_skill_frontmatter(ROOT), [])
            measure.assert_called_once_with([])
        self.assertEqual(check_repo.implicit_listing_size([]), 0)
        for unit in cfg.assessment.skill_units:
            document = (PACKAGE / unit / "SKILL.md").read_text(encoding="utf-8")
            self.assertLessEqual(len(document.splitlines()), 220)
            self.assertLessEqual(len(check_repo.read_frontmatter(document)["description"]), 250)

    def test_help(self):
        result = self.run_cli("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--allow-custom-ratio", result.stdout)
