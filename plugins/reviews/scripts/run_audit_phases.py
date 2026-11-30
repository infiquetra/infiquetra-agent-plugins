#!/usr/bin/env python3
"""Drive a running security-audit agent through three clean-thread chunks.

A long `security-audit` run in one Codex thread eventually triggers the parent
thread's automatic compaction, and the OpenAI API can then stall the turn with
error 20001326. This driver avoids that by splitting the audit at its phase
boundaries into three chunks, each in a fresh thread (`/new`) of an existing
auditor Herdr terminal:

1. `phases_1_2`: Phases 1-2 only. Writes `run-metadata.json`, `architecture.md`,
   `coverage-ledger.json`, and `scratch/phase3_manifest.json`, then stops.
2. `phases_3_4`: validates every Phase 3 candidate, writes `findings.json`,
   passes both validators, and writes `scratch/phase5_manifest.json`.
3. `phases_5_6`: independent verification of every `confirmed` and
   `needs_validation` record, both validators again, `REPORT.md`,
   `FINDINGS-DETAIL.md`, `NEEDS-VALIDATION.md`, and `run_status=complete`.

Chunks 2 and 3, and a resumed chunk 1, get a plain operational prompt that names
the files to read and write. They never invoke the `security-audit` skill macro and never re-read its
attack-class catalog, so the new thread starts small.

Waiting is event driven through `hc wait --timeout`; there is no sleep loop. The
only pauses are two fixed one-second UI settles while typing `/new`.
When a wait ends on its timeout the driver checks the terminal once with
`hc get` and waits again, up to `--chunk-timeout` seconds of wall clock for the
chunk. When the agent stops in an error state and the last 30 lines contain
`20001326`, the driver opens a new thread and resends the chunk prompt in resume
mode, at most `--max-filter-resets` times per chunk. Any other error, a blocked
prompt, a missing output file, a failing validator, or an exhausted cap ends the
run with a non-zero exit and a JSON status on stdout.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODEL = "gpt-daybreak-blue-latest"
DEFAULT_WAIT_TIMEOUT = 900
DEFAULT_CHUNK_TIMEOUT = 4 * 3600
DEFAULT_MAX_FILTER_RESETS = 3
DEFAULT_SKILL_DIR = Path("~/.agents/skills/security-audit")
FILTER_ERROR_CODE = "20001326"
NEW_THREAD_KEYS = ("/", "n", "e", "w", "enter")
SETTLE_TIMEOUT = 15
# One fixed pause after each key press of /new. `hc wait` returns at once when the
# terminal is already idle or in error, which fired the second Enter about 5 ms after
# /new, before the Codex slash menu had settled. This is a single UI settle, not a loop.
UI_SETTLE_SECONDS = 1.0
TAIL_LINES = 30
VALIDATOR_TIMEOUT = 120
PROFILES = ("standard", "deep", "quick")
STOPPED_STATES = frozenset({"idle", "done"})

Runner = Callable[..., subprocess.CompletedProcess[str]]
Clock = Callable[[], float]
Sleeper = Callable[[float], None]


class DriverError(RuntimeError):
    """A chunk failed; the message is reported in the JSON status."""


@dataclass(frozen=True)
class Chunk:
    number: int
    key: str
    title: str
    sentinels: tuple[str, ...]
    validators: bool
    new_thread: bool


CHUNKS: tuple[Chunk, ...] = (
    Chunk(
        1,
        "phases_1_2",
        "Phases 1-2: reconnaissance and coverage-led hunting",
        (
            "run-metadata.json",
            "architecture.md",
            "coverage-ledger.json",
            "scratch/phase3_manifest.json",
        ),
        validators=False,
        new_thread=False,
    ),
    Chunk(
        2,
        "phases_3_4",
        "Phases 3-4: candidate validation and structured output",
        ("findings.json", "scratch/phase5_manifest.json"),
        validators=True,
        new_thread=True,
    ),
    Chunk(
        3,
        "phases_5_6",
        "Phases 5-6: independent verification and reports",
        ("REPORT.md", "FINDINGS-DETAIL.md", "NEEDS-VALIDATION.md"),
        validators=True,
        new_thread=True,
    ),
)


# --------------------------------------------------------------------------- context


@dataclass
class RunContext:
    run_dir: Path
    repo: Path
    profile: str
    model: str
    skill_dir: Path
    sandbox_ready: bool
    peer_repos: dict[str, str] = field(default_factory=dict)
    node_hint: Mapping[str, object] | None = None
    snapshot_path: Path | None = None


def load_run_context(
    *, run_dir: Path, repo: Path, profile: str, model: str, skill_dir: Path
) -> RunContext:
    env_dir = run_dir / "env"
    ctx = RunContext(
        run_dir=run_dir,
        repo=repo,
        profile=profile,
        model=model,
        skill_dir=skill_dir,
        sandbox_ready=(env_dir / "SANDBOX_READY").is_file(),
    )
    config_path = env_dir / "sandbox-config.json"
    if config_path.is_file():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DriverError(f"cannot read {config_path}: {exc}") from exc
        if isinstance(config, Mapping):
            peers = config.get("peer_repos")
            if isinstance(peers, Mapping):
                ctx.peer_repos = {str(k): str(v) for k, v in sorted(peers.items())}
            hint = config.get("node_writable_modules_hint")
            if isinstance(hint, Mapping):
                ctx.node_hint = hint
    snapshot = env_dir / "control-plane-snapshot.json"
    if snapshot.is_file():
        ctx.snapshot_path = snapshot
    return ctx


def _context_lines(ctx: RunContext) -> list[str]:
    lines = [
        f"Target repository (read-only, never modify, never commit): {ctx.repo}",
        f"Run directory (write all outputs here): {ctx.run_dir}",
        f"Profile: {ctx.profile}. Model: {ctx.model}.",
    ]
    sandbox = ctx.run_dir / "env" / "sandbox-config.json"
    if ctx.sandbox_ready:
        lines.append(
            f"{ctx.run_dir}/env/SANDBOX_READY exists. Run every target command through "
            f"sa_sandbox.py with --run-dir {ctx.run_dir}; its settings are in {sandbox}."
        )
    else:
        lines.append(
            f"{ctx.run_dir}/env/SANDBOX_READY is absent. Do not execute target code; "
            "every finding stays needs_validation and none may be confirmed."
        )
    if ctx.peer_repos:
        lines.append("Peer repositories, read-only (host path, then sandbox mount):")
        for slug, path in ctx.peer_repos.items():
            lines.append(f"- {slug}: {path} (in the sandbox: /peers/{slug}, read-only)")
        lines.append("Use them to trace cross-repo contracts; never write to them.")
    if ctx.snapshot_path is not None:
        lines.append(
            f"Control-plane snapshot, read-only metadata: {ctx.snapshot_path}. It records "
            "branch protection, rulesets, deployment environments, Actions variables and "
            "runners, IAM trust policies, API Gateway throttling, and CloudFront security "
            "headers. Read it before claiming any of those controls is missing, and cite it "
            "as evidence."
        )
    if ctx.node_hint is not None:
        lines.append(
            "Vite/Vitest inside the sandbox: /src and /deps are read-only, so run Vitest "
            "from a /tmp mirror. These commands are verified to work on the first attempt:"
        )
        packages = ctx.node_hint.get("packages")
        if isinstance(packages, list):
            for pkg in packages:
                if not isinstance(pkg, Mapping):
                    continue
                lines.append(
                    f"- package {pkg.get('package')}: {pkg.get('mirror_command')} && "
                    f"{pkg.get('copy_source_command')} && cd {pkg.get('run_from')} && "
                    "./node_modules/.bin/vitest run <test-file>"
                )
    return lines


def _validator_lines(ctx: RunContext) -> list[str]:
    findings = shlex.quote(str(ctx.skill_dir / "validate-findings.cjs"))
    ledger = shlex.quote(str(ctx.skill_dir / "validate-coverage-ledger.cjs"))
    return [
        f"node {findings} {ctx.run_dir}/findings.json",
        f"node {ledger} {ctx.run_dir}/coverage-ledger.json",
    ]


def _hygiene_lines(ctx: RunContext) -> list[str]:
    """Parent-context hygiene and safety rules, identical in every chunk prompt."""
    return [
        "Parent hygiene and safety rules:",
        f"- Pin every subagent explicitly to model {ctx.model}; never let one inherit a "
        "different model.",
        f"- Each subagent writes only its own isolated file under {ctx.run_dir}/scratch/ "
        "and replies with the single word saved, nothing else.",
        "- The parent never reads ATTACK-CLASSES.md or the companion domain markdown files "
        "into its own context; it passes only their paths to subagents.",
        "- The parent consolidates scratch/*.json with scripts (python3 or node), never by "
        "reading every file into its own context.",
        "- Never probe live endpoints, deployed services, or cloud accounts.",
        "- Never file GitHub issues, pull requests, or comments.",
        f"- Never modify the target repository {ctx.repo} or any peer repository.",
    ]


OPERATIONAL_RULES = (
    "Work only through tool calls. Do not write chat prose, plans, or summaries to the "
    "conversation; the files are the output. Stop as soon as the listed files are written."
)


def build_chunk_prompt(chunk: Chunk, ctx: RunContext, *, resume: bool = False) -> str:
    """Return the prompt text for one chunk.

    Only a fresh chunk 1 invokes the skill macro. A chunk 1 resume and every chunk 2
    or 3 prompt is plain operational text that names the on-disk state files.
    """
    parts: list[str] = []
    if chunk.number == 1 and resume:
        parts.append(
            "Security audit, Phases 1 and 2 (resume). Continue the run whose state is on "
            "disk; this is a fresh thread, so read the files below instead of any earlier "
            "conversation."
        )
        parts.append(
            f"Read whichever of {ctx.run_dir}/run-metadata.json, {ctx.run_dir}/architecture.md, "
            f"{ctx.run_dir}/coverage-ledger.json, and the files under {ctx.run_dir}/scratch/ "
            "already exist."
        )
        parts.append(
            "Finish Phases 1 and 2 only. Make sure run-metadata.json (with the model "
            f"{ctx.model} and the profile {ctx.profile}), architecture.md, "
            "coverage-ledger.json, and scratch/phase3_manifest.json listing every Phase 3 "
            "candidate are written. Then stop. Do not start Phase 3."
        )
    elif chunk.number == 1:
        parts.append(
            f"$security-audit Full audit of {ctx.repo}. Output directory: {ctx.run_dir}. "
            f"Profile: {ctx.profile}."
        )
        parts.append(
            "Run Phases 1 and 2 only. Write run-metadata.json (record the model "
            f"{ctx.model} and the profile), architecture.md, coverage-ledger.json, and "
            "scratch/phase3_manifest.json listing every Phase 3 candidate. Then stop. Do "
            "not start Phase 3."
        )
    elif chunk.number == 2:
        parts.append(
            "Security audit, Phases 3 and 4. Continue the run whose state is on disk; this "
            "is a fresh thread, so read the files below instead of any earlier conversation."
        )
        parts.append(
            f"Read {ctx.run_dir}/run-metadata.json, {ctx.run_dir}/architecture.md, "
            f"{ctx.run_dir}/coverage-ledger.json, and {ctx.run_dir}/scratch/phase3_manifest.json."
        )
        parts.append(
            "Validate every candidate in phase3_manifest.json. Write every confirmed, "
            f"needs_validation, and rejected record to {ctx.run_dir}/findings.json. Run "
            "both validators and fix findings.json or coverage-ledger.json until both "
            "exit 0:"
        )
        parts.extend(_validator_lines(ctx))
        parts.append(
            f"Then write {ctx.run_dir}/scratch/phase5_manifest.json listing every confirmed "
            "and needs_validation record for independent verification. Do not start Phase 5."
        )
    else:
        parts.append(
            "Security audit, Phases 5 and 6. Continue the run whose state is on disk; this "
            "is a fresh thread, so read the files below instead of any earlier conversation."
        )
        parts.append(
            f"Read {ctx.run_dir}/run-metadata.json, {ctx.run_dir}/findings.json, "
            f"{ctx.run_dir}/coverage-ledger.json, and {ctx.run_dir}/scratch/phase5_manifest.json."
        )
        parts.append(
            "Independently verify every confirmed and needs_validation record listed in "
            "phase5_manifest.json, then update findings.json. Re-run both validators until "
            "both exit 0:"
        )
        parts.extend(_validator_lines(ctx))
        parts.append(
            f"Write {ctx.run_dir}/REPORT.md, {ctx.run_dir}/FINDINGS-DETAIL.md, and "
            f"{ctx.run_dir}/NEEDS-VALIDATION.md. Set run_status to complete in "
            f"run-metadata.json. Confirm `git -C {ctx.repo} status --porcelain` is empty."
        )
    if chunk.number > 1 or resume:
        parts.append(
            "Do not invoke the audit skill macro and do not re-read the parent skill's "
            "attack-class catalog; everything needed is in the run directory."
        )
    if resume:
        manifest = {
            1: "scratch/",
            2: "scratch/phase3_manifest.json",
            3: "scratch/phase5_manifest.json",
        }[chunk.number]
        parts.append(
            "RESUME: the previous thread for this chunk stopped on an API error. Keep every "
            f"output already on disk, use {ctx.run_dir}/{manifest} and the files above to see "
            "what is done, and finish only the remaining work."
        )
    parts.extend(_hygiene_lines(ctx))
    parts.extend(_context_lines(ctx))
    parts.append(OPERATIONAL_RULES)
    return "\n".join(parts)


# --------------------------------------------------------------------------- hc


class Hc:
    def __init__(self, *, hc_bin: str, target: str, runner: Runner) -> None:
        self.hc_bin = hc_bin
        self.target = target
        self._runner = runner

    def _run(self, *args: str, timeout: float | None = 60) -> subprocess.CompletedProcess[str]:
        argv = [self.hc_bin, *args]
        try:
            return self._runner(argv, capture_output=True, text=True, check=False, timeout=timeout)
        except FileNotFoundError as exc:
            raise DriverError(f"hc not found: {self.hc_bin}") from exc
        except subprocess.TimeoutExpired as exc:
            raise DriverError(f"hc {args[0]} did not return in {timeout}s") from exc

    def _json(self, *args: str, timeout: float | None = 60) -> Mapping[str, object]:
        proc = self._run(*args, timeout=timeout)
        if proc.returncode != 0:
            raise DriverError(f"hc {args[0]} failed: {(proc.stderr or proc.stdout).strip()[:300]}")
        try:
            data = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise DriverError(f"hc {args[0]} returned non-JSON output") from exc
        return data if isinstance(data, Mapping) else {}

    def keys(self, *keys: str) -> None:
        self._json("keys", self.target, *keys, "--json")

    def send(self, text: str) -> None:
        self._json("send", self.target, text, "--json")

    def wait(self, timeout: int) -> Mapping[str, object]:
        return self._json(
            "wait", self.target, "--timeout", str(timeout), "--json", timeout=timeout + 60
        )

    def get(self) -> Mapping[str, object]:
        return self._json("get", self.target, "--json")

    def tail(self, lines: int = TAIL_LINES) -> str:
        data = self._json("read", self.target, "--lines", str(lines), "--json")
        text = data.get("text")
        return text if isinstance(text, str) else ""


def _status_word(result: Mapping[str, object]) -> str | None:
    status = result.get("status")
    if isinstance(status, Mapping):
        state = status.get("state")
        return state if isinstance(state, str) else None
    return status if isinstance(status, str) else None


# --------------------------------------------------------------------------- driver


@dataclass
class ChunkReport:
    chunk: int
    key: str
    status: str = "pending"
    filter_resets: int = 0
    waits: int = 0
    missing_sentinels: list[str] = field(default_factory=list)
    validators: dict[str, int | str] = field(default_factory=dict)
    error: str | None = None


def open_new_thread(hc: Hc, *, sleeper: Sleeper = time.sleep) -> None:
    """Type /new, settle once, confirm, settle once, then wait for the new thread."""
    hc.keys(*NEW_THREAD_KEYS)
    sleeper(UI_SETTLE_SECONDS)
    hc.keys("enter")
    sleeper(UI_SETTLE_SECONDS)
    hc.wait(SETTLE_TIMEOUT)


def wait_for_chunk(
    hc: Hc, report: ChunkReport, *, wait_timeout: int, deadline: float, clock: Clock
) -> str:
    """Wait until the agent stops. Returns "stopped" or "error"; raises on anything else."""
    while True:
        remaining = int(deadline - clock())
        if remaining <= 0:
            raise DriverError(f"chunk {report.key} exceeded its wall-clock cap")
        result = hc.wait(min(wait_timeout, remaining))
        report.waits += 1
        reason = result.get("reason")
        state = _status_word(result)
        if result.get("ended") is False or reason in ("timeout", "message"):
            current = _status_word(hc.get())
            if current in STOPPED_STATES:
                return "stopped"
            if current == "error":
                return "error"
            if current == "blocked":
                raise DriverError(f"chunk {report.key}: the auditor is blocked on a prompt")
            continue
        if reason == "exit":
            raise DriverError(f"chunk {report.key}: the auditor program exited")
        if state in STOPPED_STATES:
            return "stopped"
        if state == "error":
            return "error"
        if state == "blocked":
            raise DriverError(f"chunk {report.key}: the auditor is blocked on a prompt")
        raise DriverError(
            f"chunk {report.key}: unexpected wait result reason={reason!r} status={state!r}"
        )


def missing_sentinels(chunk: Chunk, run_dir: Path) -> list[str]:
    missing = [rel for rel in chunk.sentinels if not (run_dir / rel).is_file()]
    for rel in chunk.sentinels:
        if rel.endswith(".json") and rel not in missing:
            try:
                json.loads((run_dir / rel).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                missing.append(f"{rel} (not valid JSON)")
    if chunk.number == 3:
        try:
            meta = json.loads((run_dir / "run-metadata.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
        if not isinstance(meta, Mapping) or meta.get("run_status") != "complete":
            missing.append("run-metadata.json run_status=complete")
    return missing


def run_validators(ctx: RunContext, *, runner: Runner) -> dict[str, int | str]:
    """Re-run both validators on the host. Missing node or validators are recorded, not run."""
    results: dict[str, int | str] = {}
    node = shutil.which("node")
    for script, target in (
        ("validate-findings.cjs", ctx.run_dir / "findings.json"),
        ("validate-coverage-ledger.cjs", ctx.run_dir / "coverage-ledger.json"),
    ):
        path = ctx.skill_dir / script
        if node is None or not path.is_file():
            results[script] = "not_run"
            continue
        try:
            proc = runner(
                [node, str(path), str(target)],
                capture_output=True,
                text=True,
                check=False,
                timeout=VALIDATOR_TIMEOUT,
            )
            results[script] = proc.returncode
        except subprocess.TimeoutExpired:
            results[script] = "timeout"
    return results


def target_is_clean(repo: Path, *, runner: Runner) -> bool:
    try:
        proc = runner(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except FileNotFoundError as exc:
        raise DriverError("git not found while checking target repository cleanliness") from exc
    except subprocess.TimeoutExpired as exc:
        raise DriverError(
            "git status timed out after 60s while checking target repository cleanliness"
        ) from exc
    return proc.returncode == 0 and not (proc.stdout or "").strip()


def run_chunk(
    chunk: Chunk,
    ctx: RunContext,
    hc: Hc,
    report: ChunkReport,
    *,
    wait_timeout: int,
    chunk_timeout: int,
    max_filter_resets: int,
    runner: Runner,
    clock: Clock,
    sleeper: Sleeper = time.sleep,
) -> None:
    deadline = clock() + chunk_timeout
    if chunk.new_thread:
        open_new_thread(hc, sleeper=sleeper)
    hc.send(build_chunk_prompt(chunk, ctx))
    while True:
        outcome = wait_for_chunk(
            hc, report, wait_timeout=wait_timeout, deadline=deadline, clock=clock
        )
        if outcome == "stopped":
            break
        tail = hc.tail(TAIL_LINES)
        if FILTER_ERROR_CODE not in tail:
            raise DriverError(f"chunk {chunk.key}: the auditor stopped on an error")
        if report.filter_resets >= max_filter_resets:
            raise DriverError(
                f"chunk {chunk.key}: error {FILTER_ERROR_CODE} after "
                f"{report.filter_resets} resets (cap {max_filter_resets})"
            )
        report.filter_resets += 1
        open_new_thread(hc, sleeper=sleeper)
        hc.send(build_chunk_prompt(chunk, ctx, resume=True))

    report.missing_sentinels = missing_sentinels(chunk, ctx.run_dir)
    if report.missing_sentinels:
        raise DriverError(f"chunk {chunk.key}: expected outputs are missing")
    if chunk.validators:
        report.validators = run_validators(ctx, runner=runner)
        failed = [k for k, v in report.validators.items() if v not in (0, "not_run")]
        if failed:
            raise DriverError(f"chunk {chunk.key}: validators failed: {', '.join(failed)}")
    if chunk.number == 3 and not target_is_clean(ctx.repo, runner=runner):
        raise DriverError("chunk phases_5_6: the target repository has uncommitted changes")
    report.status = "complete"


def plan(ctx: RunContext, *, start_chunk: int) -> dict[str, object]:
    chunks = []
    for chunk in CHUNKS:
        if chunk.number < start_chunk:
            continue
        chunks.append(
            {
                "chunk": chunk.number,
                "key": chunk.key,
                "title": chunk.title,
                "new_thread": chunk.new_thread,
                "prompt": build_chunk_prompt(chunk, ctx),
                "sentinels": list(chunk.sentinels)
                + (["run-metadata.json run_status=complete"] if chunk.number == 3 else []),
                "validators": chunk.validators,
            }
        )
    return {
        "dry_run": True,
        "run_dir": str(ctx.run_dir),
        "repo": str(ctx.repo),
        "sandbox_ready": ctx.sandbox_ready,
        "peer_repos": ctx.peer_repos,
        "control_plane_snapshot": str(ctx.snapshot_path) if ctx.snapshot_path else None,
        "node_writable_modules_hint": ctx.node_hint is not None,
        "chunks": chunks,
    }


def drive(
    *,
    target: str,
    ctx: RunContext,
    start_chunk: int = 1,
    wait_timeout: int = DEFAULT_WAIT_TIMEOUT,
    chunk_timeout: int = DEFAULT_CHUNK_TIMEOUT,
    max_filter_resets: int = DEFAULT_MAX_FILTER_RESETS,
    hc_bin: str = "hc",
    runner: Runner = subprocess.run,
    clock: Clock = time.monotonic,
    sleeper: Sleeper = time.sleep,
) -> dict[str, object]:
    hc = Hc(hc_bin=hc_bin, target=target, runner=runner)
    reports: list[ChunkReport] = []
    status: dict[str, object] = {"target": target, "run_dir": str(ctx.run_dir)}
    for chunk in CHUNKS:
        if chunk.number < start_chunk:
            continue
        report = ChunkReport(chunk=chunk.number, key=chunk.key)
        reports.append(report)
        try:
            run_chunk(
                chunk,
                ctx,
                hc,
                report,
                wait_timeout=wait_timeout,
                chunk_timeout=chunk_timeout,
                max_filter_resets=max_filter_resets,
                runner=runner,
                clock=clock,
                sleeper=sleeper,
            )
        except DriverError as exc:
            report.status = "failed"
            report.error = str(exc)
            status.update(status="failed", error=str(exc))
            break
    else:
        status["status"] = "complete"
    status["chunks"] = [vars(r) for r in reports]
    return status


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Drive a security-audit agent through three clean-thread phase chunks."
    )
    parser.add_argument("--target", required=True, help="Herdr terminal of the auditor agent.")
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--repo", required=True, type=Path, help="Target repository path.")
    parser.add_argument("--profile", choices=PROFILES, default="standard")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--wait-timeout", type=int, default=DEFAULT_WAIT_TIMEOUT)
    parser.add_argument(
        "--chunk-timeout",
        type=int,
        default=DEFAULT_CHUNK_TIMEOUT,
        help="Wall-clock cap per chunk in seconds (default 14400).",
    )
    parser.add_argument("--max-filter-resets", type=int, default=DEFAULT_MAX_FILTER_RESETS)
    parser.add_argument("--start-chunk", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--hc-bin", default="hc")
    parser.add_argument(
        "--skill-dir",
        type=Path,
        default=DEFAULT_SKILL_DIR,
        help="security-audit skill directory holding the two validators.",
    )
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: Runner = subprocess.run,
    clock: Clock = time.monotonic,
    sleeper: Sleeper = time.sleep,
) -> int:
    args = build_parser().parse_args(argv)
    if args.wait_timeout <= 0 or args.chunk_timeout <= 0 or args.max_filter_resets < 0:
        print(json.dumps({"status": "failed", "error": "invalid timeout or reset cap"}))
        return 2
    try:
        ctx = load_run_context(
            run_dir=args.run_dir.expanduser().resolve(),
            repo=args.repo.expanduser().resolve(),
            profile=args.profile,
            model=args.model,
            skill_dir=args.skill_dir.expanduser(),
        )
    except DriverError as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}))
        return 2
    if args.dry_run:
        print(json.dumps(plan(ctx, start_chunk=args.start_chunk), indent=2))
        return 0
    result = drive(
        target=args.target,
        ctx=ctx,
        start_chunk=args.start_chunk,
        wait_timeout=args.wait_timeout,
        chunk_timeout=args.chunk_timeout,
        max_filter_resets=args.max_filter_resets,
        hc_bin=args.hc_bin,
        runner=runner,
        clock=clock,
        sleeper=sleeper,
    )
    print(json.dumps(result, indent=2))
    if result.get("status") != "complete":
        print(f"run_audit_phases: FAILED: {result.get('error')}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
