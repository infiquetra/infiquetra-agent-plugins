"""Run the Rust source checker and verify the native pack's catalog placement."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_repo  # noqa: E402
import port_config  # noqa: E402

PACKAGE = ROOT / "plugins/rust-native-ffi"
CHECKER = PACKAGE / "skills/rust-ffi-determinism/scripts/check_ffi_surface.py"


class RustNativeFfiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sim = self.root / "sim"
        self.sim.mkdir()

    def source(self, relative, code):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(code).strip() + "\n", encoding="utf-8")
        return path

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-I", str(CHECKER), *args],
            capture_output=True,
            text=True,
            timeout=10,
        )

    def findings(self, status, *args):
        result = self.cli("--json", *args)
        self.assertEqual(result.returncode, status, (result.stdout, result.stderr))
        return [
            (
                Path(f["path"]).relative_to(self.root).as_posix(),
                f["line"],
                f["rule_id"],
                f["symbol"],
            )
            for f in json.loads(result.stdout)["findings"]
        ]

    def test_check_ffi_surface_flags_unguarded_extern_c_and_sim_hashmap(self):
        bridge = self.source("bridge.rs", 'pub unsafe extern "C" fn step() { sim::tick(); }')
        self.source("sim/a.rs", "use std::collections::{HashMap, HashSet};")
        self.source("sim/b.rs", "fn make() { let _ = HashSet::<usize>::new(); }")
        self.source("sim_tools.rs", "use std::collections::HashMap;")
        findings = self.findings(1, self.root, bridge, "--sim-dir", self.sim)
        self.assertCountEqual(
            findings,
            [
                ("bridge.rs", 1, "FFI_UNGUARDED_EXTERN_C", "step"),
                ("sim/a.rs", 1, "SIM_NONDETERMINISTIC_COLLECTION", "HashMap"),
                ("sim/a.rs", 1, "SIM_NONDETERMINISTIC_COLLECTION", "HashSet"),
                ("sim/b.rs", 1, "SIM_NONDETERMINISTIC_COLLECTION", "HashSet"),
            ],
        )

    def test_check_ffi_surface_flags_sim_nondeterministic_sources(self):
        self.source("sim/rng.rs", "fn step() { let _ = rand::thread_rng(); }")
        clock = self.source(
            "replay/clock.rs",
            """
            fn clock() {
                let _ = std::time::SystemTime /* clock */ ::
                    now();
            }
        """,
        )
        self.source("tools/clock.rs", "fn clock() { let _ = SystemTime::now(); }")
        self.assertCountEqual(
            self.findings(1, self.root, "--sim-dir", clock.parent, "--sim-dir", self.sim),
            [
                ("sim/rng.rs", 1, "SIM_NONDETERMINISTIC_SOURCE", "thread_rng"),
                ("replay/clock.rs", 2, "SIM_NONDETERMINISTIC_SOURCE", "SystemTime::now"),
            ],
        )

    def test_check_ffi_surface_accepts_catch_unwind_helper_and_btreemap_sim(self):
        self.source(
            "sim/step.rs",
            """
            use std::collections::BTreeMap;
            pub extern "C" fn step() { let _ = std::panic::catch_unwind(tick); }
            pub extern "C" fn jump() { guards::contain(tick); }
            pub extern "C" fn draw() { guarded!(paint()); }
            // ffi-panic-guarded by generated wrapper
            pub(crate) unsafe extern "C" fn wrapped() { trampoline(); }
            #[no_mangle] // ffi-panic-guarded by the same wrapper
            pub extern "C" fn attributed() { trampoline(); }
            extern "C" fn on_signature() // ffi-panic-guarded
            { trampoline(); }
            extern "C" fn in_body() {
                // ffi-panic-guarded
                trampoline();
            }
            unsafe extern "C" { fn imported(); }
            type Callback = extern "C" fn(i32);
            pub extern "C-unwind" fn unwinds() {}
        """,
        )
        self.assertEqual(
            self.findings(
                0,
                self.root,
                "--sim-dir",
                self.sim,
                "--guard-symbol",
                "contain",
                "--guard-symbol",
                "guarded",
            ),
            [],
        )

    def test_check_ffi_surface_handles_brace_strings_and_comments_cleanly(self):
        src = self.source(
            "sim/lexical.rs",
            r"""
            extern "C" fn guarded() {
                let _ = r#"}"#;
                let _ = br##" "##;
                let _ = "escaped \" }";
                let _ = ('{', '\'', '\u{7D}');
                /* { /* } */ } */
                std::panic::catch_unwind(|| {});
            }
            extern "C" fn missing() {
                /* /* nested */ catch_unwind } */
                let _ = r##" "# // ffi-panic-guarded
                    extern "C" fn fake() {} HashMap SystemTime::now "##;
                let _ = br#"} catch_unwind"#;
                let _ = "catch_unwind";
                // thread_rng HashSet catch_unwind
            }
            fn ordinary<'a>(x: &'a str) { let _ = x; }
        """,
        )
        self.assertEqual(
            self.findings(1, src, "--sim-dir", self.sim),
            [("sim/lexical.rs", 9, "FFI_UNGUARDED_EXTERN_C", "missing")],
        )

    def test_tokens_and_annotations_do_not_leak_between_functions(self):
        src = self.source(
            "scope.rs",
            """
            // ffi-panic-guarded
            extern "C" fn first() {} extern "C" fn second() { catch_unwind_extra(); }
            // ffi-panic-guarded

            extern "C" fn third(cb: extern "C" fn()) { cb(); }
            trait Api { extern "C" fn declaration(); }
            extern "C" fn fourth(_: [i32; { 1 }]) -> Array<{ 4 }> { unchecked() }
            extern "C" fn annotated() {} // ffi-panic-guarded
            extern "C" fn sibling() {}
            extern "C" fn typed() -> result_ty!{i32} { contain(|| 0) }
        """,
        )
        self.assertEqual(
            self.findings(1, src, "--guard-symbol", "contain"),
            [
                ("scope.rs", 2, "FFI_UNGUARDED_EXTERN_C", "second"),
                ("scope.rs", 5, "FFI_UNGUARDED_EXTERN_C", "third"),
                ("scope.rs", 7, "FFI_UNGUARDED_EXTERN_C", "fourth"),
                ("scope.rs", 9, "FFI_UNGUARDED_EXTERN_C", "sibling"),
            ],
        )

    def test_cli_help_and_bad_inputs(self):
        self.assertEqual(self.cli("--help").returncode, 0)
        src = self.source("clean.rs", "")
        bad = self.root / "bad.rs"
        bad.write_bytes(b"\xff")
        for args in (
            [],
            [bad],
            [self.root / "absent"],
            [src, "--sim-dir", src],
            [src, "--guard-symbol", ""],
        ):
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertTrue(result.stderr.strip())
                self.assertNotIn("Traceback", result.stderr)

    def test_rust_native_ffi_port_descriptor_and_zero_global_chars(self):
        cfg = port_config.load(PACKAGE.name, ROOT)
        self.assertTrue(cfg.is_authored)
        self.assertEqual(cfg.installation_scope, "repo")
        self.assertEqual(list(cfg.installation_tiers), ["full"])
        names = (
            "sovereign-circuit",
            "infiquetra-company",
            "argus",
            "talaria",
            "mimir",
            "ai-research-lab",
            "ai-native-engine",
            "caliber-core",
            "caliber-platform",
            "voice-forge",
        )
        self.assertCountEqual(cfg.target_repos, [f"infiquetra/{name}" for name in names])
        self.assertEqual(cfg.assessment.entrypoints, (str(CHECKER.relative_to(PACKAGE)),))
        self.assertEqual(
            set(cfg.assessment.skill_units),
            {"skills/native-cockpit-perf", "skills/rust-ffi-determinism"},
        )
        self.assertFalse(cfg.explicit_only_skills)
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
        cockpit = PACKAGE / "skills/native-cockpit-perf"
        reference = (cockpit / "references/cockpit-ux-gates.md").read_text(encoding="utf-8")
        for number in range(1, 12):
            self.assertIn(f"G-UX-{number:02}", reference)
        for name in ("G-UX-12", "Heimdall", "Mimir"):
            self.assertNotIn(name.lower(), ((cockpit / "SKILL.md").read_text() + reference).lower())
