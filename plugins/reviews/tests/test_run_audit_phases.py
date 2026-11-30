"""Unit tests for plugins/reviews/scripts/run_audit_phases.py (mocked hc and filesystem)."""

from __future__ import annotations

import ast
import contextlib
import inspect
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = ROOT / "plugins" / "reviews" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import prepare_audit_sandbox  # noqa: E402
import run_audit_phases as rap  # noqa: E402

OK = {"ended": True, "reason": "status", "status": "idle", "turn": 1, "children": []}
ERROR = {"ended": True, "reason": "status", "status": "error", "turn": 1, "children": []}
BLOCKED = {"ended": True, "reason": "status", "status": "blocked", "turn": 1, "children": []}
TIMEOUT = {"ended": False, "reason": "timeout", "status": "working", "turn": 1, "children": []}
FILTER_TAIL = "stream error: OpenAI API error 20001326: request blocked\n> "

CHUNK_OUTPUTS = {
    1: {
        "run-metadata.json": json.dumps({"run_status": "in_progress"}),
        "architecture.md": "# Architecture\n",
        "coverage-ledger.json": "[]",
        "scratch/phase3_manifest.json": "[]",
    },
    2: {"findings.json": "[]", "scratch/phase5_manifest.json": "[]"},
    3: {
        "REPORT.md": "# Report\n",
        "FINDINGS-DETAIL.md": "# Detail\n",
        "NEEDS-VALIDATION.md": "# Needs validation\n",
        "run-metadata.json": json.dumps({"run_status": "complete"}),
    },
}


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeAuditor:
    """`subprocess.run` stand-in for `hc`, `node`, and `git`.

    `attempts[chunk]` is a list of attempts; each attempt is the list of `hc wait`
    results returned after one prompt send. The chunk's output files are written
    when the last attempt ends with a stopped state, unless `write_outputs` is False.
    """

    def __init__(
        self,
        run_dir: Path,
        clock: FakeClock,
        *,
        attempts: dict[int, list[list[dict[str, object]]]] | None = None,
        tails: dict[int, str] | None = None,
        get_state: str = "working",
        write_outputs: bool = True,
        validator_rc: int = 0,
        git_status: str = "",
        git_exc: Exception | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.clock = clock
        self.attempts = attempts or {}
        self.tails = tails or {}
        self.get_state = get_state
        self.write_outputs = write_outputs
        self.validator_rc = validator_rc
        self.git_status = git_status
        self.git_exc = git_exc
        self.calls: list[list[str]] = []
        self.prompts: list[tuple[int, str]] = []
        self._queue: list[dict[str, object]] = []
        self._chunk = 0
        self._sends: dict[int, int] = {}

    @staticmethod
    def chunk_of(text: str) -> int:
        if "Phases 3 and 4" in text:
            return 2
        if "Phases 5 and 6" in text:
            return 3
        return 1

    def ops(self) -> list[str]:
        out = []
        for call in self.calls:
            if call[0] == "sleep":
                out.append(f"sleep {call[1]}")
            elif call[0] != "hc":
                out.append(call[0] if call[0] in ("git",) else "node")
            elif call[1] == "keys":
                out.append("keys " + " ".join(call[3:-1]))
            elif call[1] == "wait":
                out.append(f"wait {call[call.index('--timeout') + 1]}")
            else:
                out.append(call[1])
        return out

    def _ok(self, payload: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(self.calls[-1], 0, json.dumps(payload), "")

    def __call__(self, argv, **kwargs):  # type: ignore[no-untyped-def]
        argv = list(argv)
        self.calls.append(argv)
        if argv[0] == "git":
            if self.git_exc is not None:
                raise self.git_exc
            return subprocess.CompletedProcess(argv, 0, self.git_status, "")
        if argv[0] != "hc":
            return subprocess.CompletedProcess(argv, self.validator_rc, "", "")
        cmd = argv[1]
        if cmd == "keys":
            return self._ok({"turn": 1, "status": "idle"})
        if cmd == "send":
            text = argv[3]
            chunk = self.chunk_of(text)
            self._chunk = chunk
            self.prompts.append((chunk, text))
            index = self._sends.get(chunk, 0)
            self._sends[chunk] = index + 1
            plan = self.attempts.get(chunk, [[OK]])
            self._queue = list(plan[min(index, len(plan) - 1)])
            self._last_attempt = index >= len(plan) - 1
            return self._ok({"turn": 2, "status": "working"})
        if cmd == "wait":
            timeout = int(argv[argv.index("--timeout") + 1])
            if timeout == rap.SETTLE_TIMEOUT:
                return self._ok(OK)
            self.clock.now += timeout
            result = self._queue.pop(0) if self._queue else TIMEOUT
            if (
                result.get("status") in rap.STOPPED_STATES
                and self._last_attempt
                and self.write_outputs
            ):
                for rel, body in CHUNK_OUTPUTS[self._chunk].items():
                    path = self.run_dir / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(body, encoding="utf-8")
            return self._ok(result)
        if cmd == "get":
            return self._ok({"address": "t1", "status": {"state": self.get_state}})
        if cmd == "read":
            return self._ok({"text": self.tails.get(self._chunk, "> "), "complete": True})
        raise AssertionError(f"unexpected hc command {argv}")


class _DriverCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.run_dir = base / "run"
        (self.run_dir / "env").mkdir(parents=True)
        self.repo = base / "example-org-app"
        self.repo.mkdir()
        self.skill_dir = base / "skill"
        self.skill_dir.mkdir()
        for name in ("validate-findings.cjs", "validate-coverage-ledger.cjs"):
            (self.skill_dir / name).write_text("// fake\n", encoding="utf-8")
        self.clock = FakeClock()
        which = mock.patch.object(rap.shutil, "which", return_value="/usr/bin/node")
        which.start()
        self.addCleanup(which.stop)

    def ctx(self) -> rap.RunContext:
        return rap.load_run_context(
            run_dir=self.run_dir.resolve(),
            repo=self.repo.resolve(),
            profile="standard",
            model=rap.DEFAULT_MODEL,
            skill_dir=self.skill_dir,
        )

    @staticmethod
    def sleeper(auditor: FakeAuditor | None):  # type: ignore[no-untyped-def]
        def _sleep(seconds: float) -> None:
            if auditor is None:
                raise AssertionError("no sleep expected")
            auditor.calls.append(["sleep", f"{seconds:g}"])

        return _sleep

    def drive(self, auditor: FakeAuditor, **kwargs: object) -> dict[str, object]:
        return rap.drive(
            target="example-auditor",
            ctx=self.ctx(),
            runner=auditor,
            clock=self.clock,
            sleeper=self.sleeper(auditor),
            **kwargs,  # type: ignore[arg-type]
        )

    def main(self, auditor: FakeAuditor | None, *extra: str) -> tuple[int, dict[str, object]]:
        out = io.StringIO()
        err = io.StringIO()
        argv = [
            "--target",
            "example-auditor",
            "--run-dir",
            str(self.run_dir),
            "--repo",
            str(self.repo),
            "--skill-dir",
            str(self.skill_dir),
            *extra,
        ]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rap.main(
                argv,
                runner=auditor or _forbidden_runner,
                clock=self.clock,
                sleeper=self.sleeper(auditor),
            )
        return code, json.loads(out.getvalue())


def _forbidden_runner(*args, **kwargs):  # type: ignore[no-untyped-def]
    raise AssertionError("no command may run")


NEW_THREAD = [
    "keys / n e w enter",
    "sleep 1",
    "keys enter",
    "sleep 1",
    f"wait {rap.SETTLE_TIMEOUT}",
]
HYGIENE_CLAUSES = (
    f"Pin every subagent explicitly to model {rap.DEFAULT_MODEL}",
    "replies with the single word saved",
    "never reads ATTACK-CLASSES.md or the companion domain markdown files into its own context",
    "passes only their paths to subagents",
    "consolidates scratch/*.json with scripts",
    "Never probe live endpoints",
    "Never file GitHub issues",
    "Never modify the target repository",
    "or any peer repository",
)


def _assert_no_attack_class_read(case: unittest.TestCase, text: str) -> None:
    """ATTACK-CLASSES may appear only inside the rule that forbids reading it."""
    for line in text.splitlines():
        if "ATTACK-CLASSES" in line or "attack-class" in line:
            case.assertTrue(
                "never reads" in line or "do not re-read" in line,
                f"attack-class catalog mentioned outside a prohibition: {line!r}",
            )


class CleanRunTests(_DriverCase):
    def test_three_chunks_complete_with_new_thread_before_chunks_two_and_three(self) -> None:
        auditor = FakeAuditor(self.run_dir, self.clock)
        result = self.drive(auditor)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(
            auditor.ops(),
            ["send", "wait 900"]
            + NEW_THREAD
            + ["send", "wait 900", "node", "node"]
            + NEW_THREAD
            + ["send", "wait 900", "node", "node", "git"],
        )
        self.assertEqual([c for c, _ in auditor.prompts], [1, 2, 3])
        chunks = result["chunks"]
        self.assertEqual([c["status"] for c in chunks], ["complete"] * 3)
        self.assertEqual(
            chunks[1]["validators"], {"validate-findings.cjs": 0, "validate-coverage-ledger.cjs": 0}
        )
        git = [c for c in auditor.calls if c[0] == "git"][0]
        self.assertEqual(git, ["git", "-C", str(self.repo.resolve()), "status", "--porcelain"])
        for call in auditor.calls:
            if call[0] == "hc":
                self.assertEqual(call[2], "example-auditor")

    def test_main_exits_zero_and_prints_json_status(self) -> None:
        code, status = self.main(FakeAuditor(self.run_dir, self.clock))
        self.assertEqual(code, 0)
        self.assertEqual(status["status"], "complete")

    def test_timeout_checks_once_and_rewaits(self) -> None:
        auditor = FakeAuditor(self.run_dir, self.clock, attempts={1: [[TIMEOUT, OK]]})
        result = self.drive(auditor)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(auditor.ops()[:4], ["send", "wait 900", "get", "wait 900"])
        self.assertEqual(result["chunks"][0]["waits"], 2)

    def test_start_chunk_two_opens_a_new_thread_first(self) -> None:
        auditor = FakeAuditor(self.run_dir, self.clock)
        result = self.drive(auditor, start_chunk=2)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(auditor.ops()[: len(NEW_THREAD) + 1], NEW_THREAD + ["send"])
        self.assertEqual([c for c, _ in auditor.prompts], [2, 3])


class PromptTests(_DriverCase):
    def _write_context(self) -> None:
        _, hint = prepare_audit_sandbox.build_node_writable_modules_hint(["app", "infra"])
        config = {
            "ecosystem": "node-npm",
            "peer_repos": {"contracts": "/srv/example-org-contracts"},
            "node_writable_modules_hint": hint,
        }
        env = self.run_dir / "env"
        (env / "sandbox-config.json").write_text(json.dumps(config), encoding="utf-8")
        (env / "control-plane-snapshot.json").write_text("{}", encoding="utf-8")
        (env / "SANDBOX_READY").write_text("{}", encoding="utf-8")

    def test_peer_repos_snapshot_and_vite_hint_reach_every_chunk_prompt(self) -> None:
        self._write_context()
        auditor = FakeAuditor(self.run_dir, self.clock)
        self.assertEqual(self.drive(auditor)["status"], "complete")
        snapshot = str(self.run_dir.resolve() / "env" / "control-plane-snapshot.json")
        for chunk, text in auditor.prompts:
            with self.subTest(chunk=chunk):
                self.assertIn("/srv/example-org-contracts", text)
                self.assertIn("/peers/contracts, read-only", text)
                self.assertIn(snapshot, text)
                self.assertIn(
                    "mkdir -p /tmp/app/node_modules && "
                    "cp -as /deps/app/node_modules/. /tmp/app/node_modules/",
                    text,
                )
                self.assertIn("cp -as /deps/infra/node_modules/.", text)
                self.assertIn("./node_modules/.bin/vitest run", text)
                self.assertIn("SANDBOX_READY exists", text)
                self.assertIn(rap.OPERATIONAL_RULES, text)

    def test_missing_context_is_omitted_and_sandbox_absence_blocks_confirmation(self) -> None:
        text = rap.build_chunk_prompt(rap.CHUNKS[1], self.ctx())
        self.assertNotIn("/peers/", text)
        self.assertNotIn("control-plane-snapshot", text)
        self.assertNotIn("cp -as", text)
        self.assertIn("SANDBOX_READY is absent", text)
        self.assertIn("none may be confirmed", text)

    def test_new_thread_prompts_never_invoke_the_skill_macro(self) -> None:
        self._write_context()
        ctx = self.ctx()
        first = rap.build_chunk_prompt(rap.CHUNKS[0], ctx)
        self.assertTrue(first.startswith("$security-audit "))
        self.assertIn("Do not start Phase 3", first)
        _assert_no_attack_class_read(self, first)
        resumed_first = rap.build_chunk_prompt(rap.CHUNKS[0], ctx, resume=True)
        self.assertNotIn("$security-audit", resumed_first)
        _assert_no_attack_class_read(self, resumed_first)
        self.assertIn("Phases 1 and 2 (resume)", resumed_first)
        self.assertIn("Do not start Phase 3", resumed_first)
        self.assertIn("do not re-read the parent skill's attack-class catalog", resumed_first)
        self.assertIn(f"{ctx.run_dir}/scratch/", resumed_first)
        self.assertIn("RESUME:", resumed_first)
        for chunk in rap.CHUNKS[1:]:
            for resume in (False, True):
                with self.subTest(chunk=chunk.key, resume=resume):
                    text = rap.build_chunk_prompt(chunk, ctx, resume=resume)
                    self.assertTrue(chunk.new_thread)
                    self.assertNotIn("$security-audit", text)
                    _assert_no_attack_class_read(self, text)
                    self.assertIn("validate-findings.cjs", text)
                    self.assertIn("validate-coverage-ledger.cjs", text)
                    self.assertEqual("RESUME:" in text, resume)
        third = rap.build_chunk_prompt(rap.CHUNKS[2], ctx)
        self.assertIn("run_status to complete", third)
        self.assertIn("status --porcelain", third)

    def test_every_prompt_carries_the_parent_hygiene_and_safety_clauses(self) -> None:
        ctx = self.ctx()
        for chunk in rap.CHUNKS:
            for resume in (False, True):
                text = rap.build_chunk_prompt(chunk, ctx, resume=resume)
                for clause in HYGIENE_CLAUSES:
                    with self.subTest(chunk=chunk.key, resume=resume, clause=clause):
                        self.assertIn(clause, text)
        ctx.model = "example-model-x"
        self.assertIn(
            "Pin every subagent explicitly to model example-model-x",
            rap.build_chunk_prompt(rap.CHUNKS[0], ctx),
        )

    def test_dry_run_prints_the_plan_without_running_anything(self) -> None:
        self._write_context()
        code, plan = self.main(None, "--dry-run", "--start-chunk", "2")
        self.assertEqual(code, 0)
        self.assertTrue(plan["dry_run"])
        self.assertEqual([c["key"] for c in plan["chunks"]], ["phases_3_4", "phases_5_6"])
        self.assertTrue(all(c["new_thread"] for c in plan["chunks"]))
        self.assertIn("run-metadata.json run_status=complete", plan["chunks"][1]["sentinels"])
        self.assertEqual(plan["peer_repos"], {"contracts": "/srv/example-org-contracts"})
        self.assertTrue(plan["node_writable_modules_hint"])
        self.assertNotIn("$security-audit", json.dumps(plan["chunks"]))


class FilterRecoveryTests(_DriverCase):
    def test_20001326_resets_thread_and_resumes_within_the_cap(self) -> None:
        auditor = FakeAuditor(
            self.run_dir,
            self.clock,
            attempts={2: [[ERROR], [ERROR], [OK]]},
            tails={2: FILTER_TAIL},
        )
        result = self.drive(auditor)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["chunks"][1]["filter_resets"], 2)
        chunk2 = [t for c, t in auditor.prompts if c == 2]
        self.assertEqual(len(chunk2), 3)
        self.assertNotIn("RESUME:", chunk2[0])
        self.assertTrue(all("RESUME:" in t for t in chunk2[1:]))
        ops = auditor.ops()
        self.assertEqual(ops.count("read"), 2)
        self.assertEqual(ops.count("keys / n e w enter"), 4)  # chunk 2, two resets, chunk 3
        read_calls = [c for c in auditor.calls if c[:2] == ["hc", "read"]]
        self.assertTrue(all(c[3:5] == ["--lines", "30"] for c in read_calls))

    def test_chunk_one_resume_is_plain_and_never_reinvokes_the_macro(self) -> None:
        auditor = FakeAuditor(
            self.run_dir,
            self.clock,
            attempts={1: [[ERROR], [OK]]},
            tails={1: FILTER_TAIL},
        )
        result = self.drive(auditor)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["chunks"][0]["filter_resets"], 1)
        chunk1 = [t for c, t in auditor.prompts if c == 1]
        self.assertEqual(len(chunk1), 2)
        self.assertTrue(chunk1[0].startswith("$security-audit "))
        self.assertNotIn("$security-audit", chunk1[1])
        self.assertIn("RESUME:", chunk1[1])
        _assert_no_attack_class_read(self, chunk1[1])
        self.assertEqual(auditor.ops()[:8], ["send", "wait 900", "read"] + NEW_THREAD)

    def test_exhausted_reset_cap_fails_loudly(self) -> None:
        auditor = FakeAuditor(
            self.run_dir,
            self.clock,
            attempts={2: [[ERROR], [ERROR]]},
            tails={2: FILTER_TAIL},
        )
        code, status = self.main(auditor, "--max-filter-resets", "1")
        self.assertEqual(code, 1)
        self.assertEqual(status["status"], "failed")
        self.assertIn("cap 1", status["error"])
        self.assertEqual(status["chunks"][-1]["filter_resets"], 1)
        self.assertEqual([c for c, _ in auditor.prompts], [1, 2, 2])

    def test_other_errors_fail_closed_without_a_reset(self) -> None:
        auditor = FakeAuditor(
            self.run_dir,
            self.clock,
            attempts={2: [[ERROR]]},
            tails={2: "error: 429 rate limit exceeded\n"},
        )
        code, status = self.main(auditor)
        self.assertEqual(code, 1)
        self.assertIn("stopped on an error", status["error"])
        self.assertEqual(auditor.ops().count("keys / n e w enter"), 1)

    def test_blocked_and_exited_auditors_fail(self) -> None:
        exited = {"ended": True, "reason": "exit", "exit_code": 1, "turn": 1, "children": []}
        for wait_result, needle in ((BLOCKED, "blocked"), (exited, "exited")):
            with self.subTest(needle=needle):
                auditor = FakeAuditor(self.run_dir, self.clock, attempts={1: [[wait_result]]})
                result = self.drive(auditor)
                self.assertEqual(result["status"], "failed")
                self.assertIn(needle, result["error"])


class FailClosedTests(_DriverCase):
    def test_wall_clock_cap_ends_a_chunk_that_never_stops(self) -> None:
        auditor = FakeAuditor(self.run_dir, self.clock, attempts={1: [[TIMEOUT] * 50]})
        code, status = self.main(auditor, "--wait-timeout", "600", "--chunk-timeout", "1800")
        self.assertEqual(code, 1)
        self.assertIn("wall-clock cap", status["error"])
        self.assertEqual(status["chunks"][0]["waits"], 3)

    def test_missing_outputs_fail_the_chunk(self) -> None:
        auditor = FakeAuditor(self.run_dir, self.clock, write_outputs=False)
        result = self.drive(auditor)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["chunks"][0]["missing_sentinels"], list(rap.CHUNKS[0].sentinels))

    def test_invalid_json_output_counts_as_missing(self) -> None:
        auditor = FakeAuditor(self.run_dir, self.clock)
        result = self.drive(auditor, start_chunk=1)
        self.assertEqual(result["status"], "complete")
        (self.run_dir / "findings.json").write_text("{not json", encoding="utf-8")
        self.assertIn(
            "findings.json (not valid JSON)", rap.missing_sentinels(rap.CHUNKS[1], self.run_dir)
        )

    def test_run_status_must_be_complete_after_chunk_three(self) -> None:
        for rel, body in {**CHUNK_OUTPUTS[1], **CHUNK_OUTPUTS[2], **CHUNK_OUTPUTS[3]}.items():
            path = self.run_dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        (self.run_dir / "run-metadata.json").write_text('{"run_status": "in_progress"}', "utf-8")
        self.assertEqual(
            rap.missing_sentinels(rap.CHUNKS[2], self.run_dir),
            ["run-metadata.json run_status=complete"],
        )

    def test_failing_validator_and_dirty_target_fail(self) -> None:
        auditor = FakeAuditor(self.run_dir, self.clock, validator_rc=1)
        result = self.drive(auditor)
        self.assertEqual(result["status"], "failed")
        self.assertIn("validators failed", result["error"])

        auditor = FakeAuditor(self.run_dir, self.clock, git_status=" M src/app.ts\n")
        result = self.drive(auditor)
        self.assertEqual(result["status"], "failed")
        self.assertIn("uncommitted changes", result["error"])

    def test_git_missing_or_timeout_emits_structured_failure(self) -> None:
        for exc, needle in (
            (FileNotFoundError("git"), "git not found"),
            (subprocess.TimeoutExpired(["git"], 60), "git status timed out"),
        ):
            with self.subTest(exc=type(exc).__name__):
                auditor = FakeAuditor(self.run_dir, self.clock, git_exc=exc)
                code, status = self.main(auditor)
                self.assertEqual(code, 1)
                self.assertEqual(status["status"], "failed")
                self.assertIn(needle, status["error"])
                self.assertEqual(status["chunks"][-1]["status"], "failed")
                self.assertIn(needle, status["chunks"][-1]["error"])

    def test_invalid_arguments_exit_two(self) -> None:
        code, status = self.main(None, "--wait-timeout", "0")
        self.assertEqual(code, 2)
        self.assertEqual(status["status"], "failed")


class OpenNewThreadTests(unittest.TestCase):
    def test_keys_then_fixed_settles_then_wait_in_order(self) -> None:
        log: list[str] = []

        class _Hc:
            def keys(self, *keys: str) -> None:
                log.append("keys " + " ".join(keys))

            def wait(self, timeout: int) -> dict[str, object]:
                log.append(f"wait {timeout}")
                return OK

        rap.open_new_thread(_Hc(), sleeper=lambda s: log.append(f"sleep {s:g}"))  # type: ignore[arg-type]
        self.assertEqual(log, NEW_THREAD)
        self.assertEqual(rap.UI_SETTLE_SECONDS, 1.0)

    def test_default_sleeper_is_time_sleep(self) -> None:
        for func in (rap.open_new_thread, rap.run_chunk, rap.drive, rap.main):
            with self.subTest(func=func.__name__):
                default = inspect.signature(func).parameters["sleeper"].default
                self.assertIs(default, time.sleep)


class SourceGuardTests(unittest.TestCase):
    def test_sleeper_is_called_only_twice_in_open_new_thread_and_never_in_a_loop(self) -> None:
        source = (SCRIPTS_DIR / "run_audit_phases.py").read_text(encoding="utf-8")
        self.assertNotIn("time.sleep(", source)
        tree = ast.parse(source)
        calls: list[str] = []

        def visit(node: ast.AST, func: str | None, in_loop: bool) -> None:
            for child in ast.iter_child_nodes(node):
                name = child.name if isinstance(child, ast.FunctionDef) else func
                loop = in_loop or isinstance(child, (ast.While, ast.For))
                if isinstance(child, ast.FunctionDef):
                    loop = False
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Name)
                    and child.func.id == "sleeper"
                ):
                    self.assertFalse(loop, "sleeper called inside a loop")
                    calls.append(str(func))
                visit(child, name, loop)

        visit(tree, None, False)
        self.assertEqual(calls, ["open_new_thread", "open_new_thread"])


if __name__ == "__main__":
    unittest.main()
