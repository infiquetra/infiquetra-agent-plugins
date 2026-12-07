#!/usr/bin/env python3
"""Offline pre-flight checks for Apple delivery work.

The guard reads files, environment variables, and JSON that other tools wrote.
It never opens a network connection and never calls App Store Connect. Each
subcommand answers one question before time or an approval is spent:

    release-preflight   may this upload start at all?
    artifact-check      does the build link SDK 26 or later, with no quarantine flag?
    p8-leftover         did a temporary App Store Connect key file stay behind?
    receipt-check       did the release reach all four Internal TestFlight states?
    pre-ci-route        which Simulator host runs the local checks, and may Liquid run?
    xcode-cloud-lint    does ci_post_clone.sh cap test devices and stay lean?
    device-lab          is the required physical hardware ready right now?

Exit codes are the same for every subcommand: 0 passed, 1 a check failed,
2 bad usage or unreadable input, 3 refused by policy, 75 blocked on a person.
With --json the guard prints one JSON object on stdout. Messages for people
always go to stderr.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import plistlib
import re
import shlex
import subprocess
import sys
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

SCHEMA = "apple-delivery-guard/v1"

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_BLOCKED = 75
OUTCOMES = {
    EXIT_PASS: "pass",
    EXIT_FAIL: "fail",
    EXIT_USAGE: "fail",
    EXIT_REFUSED: "refused",
    EXIT_BLOCKED: "blocked",
}

# Shared constants. home-lab's scripts/audit_apple_ci_portfolio.py defines the
# same names with the same values, and both test suites assert them.
MINIMUM_SDK_MAJOR = 26
MAC_MINI_SSH_HOST = "jeff-mac-mini.infiquetra.com"
UTM_GUEST_HOST = "macos-test-02.local"
SIM_HOST_ORDER = [MAC_MINI_SSH_HOST, UTM_GUEST_HOST]
GUEST_RUNNER_LOCK = "~/native-test-workspace/infiquetra-company/.guest-runner.lock"
AXE_TAP_STYLE = "simulator"
CLOUD_CI_ENV_ANY = ("GITHUB_ACTIONS", "CI_XCODE_CLOUD")
CI_ENV_TRUTHY = ("true", "TRUE", "1")
PRE_CI_LOCAL_OPT_IN_ENV = "PRE_CI_LOCAL_OPT_IN"
PRE_CI_BUDGET_SECONDS = 180
LIQUID_RUBRIC_SCHEMA = "infiquetra.reviews.visual-rubric/v1"
LIQUID_PASS_FLOOR = 3.8
ILLUSTRATED_CANVAS_DROP_CHECKS = ["panel_misalignment", "collapsed_focal_canvas"]
ASC_TELEMETRY_ENV = "ASC_TELEMETRY_DISABLED"
ASC_TELEMETRY_VALUE = "1"
EXPORT_OPTIONS_INTERNAL_KEY = "testFlightInternalTestingOnly"
P8_GLOB = "asc-*.p8"
P8_SCAN_DIRS = ("/tmp", "$TMPDIR")
INTERNAL_GROUP_ATTACHMENTS = ("added", "automatic: the group has access to all builds")
RECEIPT_READY_STATUS = "internal_testflight_ready"
HOLD_MARKER = "HG-STORE-ACCOUNTS"
HOLD_MARKER_FILE = "fastlane/Fastfile"
STORE_HOLDS = {
    "infiquetra/campps-ios": {
        "hold": HOLD_MARKER,
        "issue": "infiquetra/campps-context-library#573",
        "approval_env": "HG_STORE_ACCOUNTS_APPROVED",
        "approval_value": "true",
    }
}
XC_MAX_PR_DESTINATIONS = 2
XC_POST_CLONE_BUDGET_MAX = 60
XC_POST_CLONE_GLOB = "**/ci_scripts/ci_post_clone.sh"
PROBE_SCHEMA = "mac-mini-bench-probe/v1"
PROBE_STATUSES = ("ok", "locked", "offline", "missing", "warn", "critical", "violation", "error")
# Each tag and the probe check that carries its reason and action text.
PROBE_ENV_CHECKS = {
    "env:ios-sim": "ios_sim",
    "env:ios-device": "ios_devices",
    "env:ipados-device": "ipados_devices",
    "env:android-pixel": "android_adb",
    "env:audio-mic": "usb_audio_inputs",
    "env:mac-safari": "safari_driver",
    "env:macos-intel": "intel_mac_ssh",
    "host:utm-guard": "utm_running_guests",
    "host:memory": "memory_pressure",
}
PROBE_ENV_TAGS = tuple(tag for tag in PROBE_ENV_CHECKS if tag.startswith("env:"))
PROBE_HOST_TAGS = tuple(tag for tag in PROBE_ENV_CHECKS if tag.startswith("host:"))
# Tags that only a physical device or machine can satisfy.
PHYSICAL_ENV_TAGS = frozenset(
    {"env:ios-device", "env:ipados-device", "env:android-pixel", "env:audio-mic", "env:macos-intel"}
)
SIMULATOR_ENV_TAG = "env:ios-sim"

QUARANTINE_ATTRIBUTE = "com.apple.quarantine"
SDK_NAME_PATTERN = re.compile(r"^(iphoneos|iphonesimulator|macosx|watchos|appletvos|xros)(\d+)")
HARDWARE_FINDING_CODES = {
    "locked": "HARDWARE_LOCKED",
    "offline": "HARDWARE_OFFLINE",
    "missing": "HARDWARE_TOOL_MISSING",
}
HOST_ALIASES = {
    MAC_MINI_SSH_HOST: MAC_MINI_SSH_HOST,
    MAC_MINI_SSH_HOST.split(".")[0]: MAC_MINI_SSH_HOST,
    UTM_GUEST_HOST: UTM_GUEST_HOST,
    UTM_GUEST_HOST.split(".")[0]: UTM_GUEST_HOST,
}


def run_command(argv: Sequence[str], timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    """Start another program. Every external command (git, xattr, plutil) goes through here."""
    return subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout, check=False)


class GuardInputError(Exception):
    """Bad usage, unreadable or malformed input, or a tool this platform lacks. Exit 2."""

    def __init__(self, message: str, *, code: str = "INPUT_ERROR", path: str | None = None):
        super().__init__(message)
        self.code = code
        self.path = path


@dataclass
class Context:
    """What a run may read from outside its arguments. Tests replace each part."""

    env: Mapping[str, str]
    runner: Callable[..., Any] | None = None
    stdin: TextIO | None = None

    def run(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        # Looked up at call time so a test that replaces run_command takes effect.
        runner = self.runner or run_command
        try:
            return runner(list(argv))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GuardInputError(
                f"could not run {argv[0]}: {exc}", code="TOOL_UNAVAILABLE", path=argv[0]
            ) from exc


@dataclass
class Report:
    command: str
    findings: list[dict[str, Any]] = field(default_factory=list)
    result: dict[str, Any] = field(default_factory=dict)

    def add(
        self,
        code: str,
        message: str,
        *,
        severity: str = "error",
        path: str | None = None,
        line: int | None = None,
    ) -> None:
        self.findings.append(
            {"code": code, "severity": severity, "message": message, "path": path, "line": line}
        )

    def envelope(self, exit_code: int) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "command": self.command,
            "outcome": OUTCOMES[exit_code],
            "exit_code": exit_code,
            "findings": self.findings,
            "result": self.result,
        }


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def read_bytes(path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise GuardInputError(f"cannot read {path}: {exc.strerror or exc}", path=path) from exc


def parse_plist(data: bytes, label: str) -> dict[str, Any]:
    try:
        parsed = plistlib.loads(data)
    except Exception as exc:  # plistlib raises several unrelated types on bad input
        raise GuardInputError(f"{label} is not a readable property list: {exc}", path=label) from exc
    if not isinstance(parsed, dict):
        raise GuardInputError(f"{label} is not a property list dictionary", path=label)
    return parsed


def load_plist(path: str, ctx: Context) -> dict[str, Any]:
    """Read a property list, asking plutil to convert a format plistlib cannot parse."""
    data = read_bytes(path)
    try:
        return parse_plist(data, path)
    except GuardInputError as first:
        try:
            converted = ctx.run(["plutil", "-convert", "xml1", "-o", "-", path])
        except GuardInputError:
            raise first from None
        if converted.returncode != 0:
            raise first from None
        return parse_plist(str(converted.stdout).encode("utf-8"), path)


def load_json_object(path: str, ctx: Context) -> dict[str, Any]:
    if path == "-":
        text = (ctx.stdin or sys.stdin).read()
    else:
        text = read_bytes(path).decode("utf-8", errors="replace")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GuardInputError(f"{path} is not valid JSON: {exc}", path=path) from exc
    if not isinstance(parsed, dict):
        raise GuardInputError(f"{path} must hold one JSON object", path=path)
    return parsed


def load_probe(path: str, ctx: Context) -> dict[str, Any]:
    probe = load_json_object(path, ctx)
    label = "The probe report on stdin" if path == "-" else path
    if probe.get("schema") != PROBE_SCHEMA:
        raise GuardInputError(
            f"{label} has schema {probe.get('schema')!r}; expected {PROBE_SCHEMA!r}",
            code="PROBE_SCHEMA_MISMATCH",
            path=path,
        )
    # Routing and readiness both depend on the host guard. A report that does not
    # state it as true or false cannot be read as "the host is healthy".
    if not isinstance(probe.get("host_guard_ok"), bool):
        raise GuardInputError(
            f"{label} does not state host_guard_ok as true or false, so host health is unknown",
            code="PROBE_SCHEMA_MISMATCH",
            path=path,
        )
    return probe


# --- release-preflight -------------------------------------------------------


def repo_slug(repo: Path, ctx: Context) -> str | None:
    """The origin remote as lower-case owner/name, or None when it cannot be read."""
    try:
        done = ctx.run(["git", "-C", str(repo), "remote", "get-url", "origin"])
    except GuardInputError:
        return None
    if done.returncode != 0:
        return None
    url = str(done.stdout).strip()
    url = url[:-4] if url.endswith(".git") else url
    parts = [part for part in re.split(r"[:/]", url.rstrip("/")) if part]
    if len(parts) < 2:
        return None
    return f"{parts[-2]}/{parts[-1]}".lower()


def hold_marker_line(repo: Path) -> int | None:
    """The line of fastlane/Fastfile that carries the hold marker, or None.

    Only a Fastfile that does not exist means "no marker". One that exists but
    cannot be read or decoded might carry the marker, so it stops the run.
    """

    def unreadable(reason: str) -> GuardInputError:
        return GuardInputError(
            f"{HOLD_MARKER_FILE} exists but cannot be read ({reason}), so the store-account hold "
            f"{HOLD_MARKER} cannot be ruled out.",
            path=HOLD_MARKER_FILE,
        )

    path = repo / HOLD_MARKER_FILE
    try:
        data = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        if path.is_symlink():
            raise unreadable("it is a link to a file that does not exist") from None
        return None
    except OSError as exc:
        raise unreadable(exc.strerror or str(exc)) from exc
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise unreadable("it is not UTF-8 text") from exc
    if "\x00" in text:
        raise unreadable("it holds NUL bytes, so it is not UTF-8 text")
    for number, line in enumerate(text.splitlines(), start=1):
        if HOLD_MARKER in line:
            return number
    return None


def cmd_release_preflight(args: argparse.Namespace, ctx: Context, report: Report) -> int:
    report.result.update({"target": args.target, "group": args.group})
    approvals = (
        (
            args.target == "external" and not args.confirm_external,
            "EXTERNAL_TESTFLIGHT_UNAPPROVED",
            "External TestFlight needs the operator's approval for this run: pass --confirm-external.",
        ),
        (
            args.target == "app-store" and not args.confirm_app_store_review,
            "APP_STORE_REVIEW_UNAPPROVED",
            "App Store Review needs the operator's approval for this run: "
            "pass --confirm-app-store-review.",
        ),
        (
            args.new_app_record and not args.confirm_new_app_record,
            "NEW_APP_RECORD_UNAPPROVED",
            "Creating an App Store Connect app record needs the operator's approval for this run: "
            "pass --confirm-new-app-record.",
        ),
    )
    for unapproved, code, message in approvals:
        if unapproved:
            report.add(code, message)
            return EXIT_REFUSED

    repo = Path(args.repo)
    if not repo.is_dir():
        raise GuardInputError(f"--repo {args.repo} is not a directory", path=args.repo)
    slug = repo_slug(repo, ctx)
    marker_line = hold_marker_line(repo)
    hold = STORE_HOLDS.get(slug) if slug else None
    if hold is None and marker_line is not None:
        # The marker alone applies the hold, so an unreadable remote fails closed.
        hold = next(record for record in STORE_HOLDS.values() if record["hold"] == HOLD_MARKER)
    report.result.update({"repository": slug, "hold": hold["hold"] if hold else None})
    if hold:
        where = {"path": HOLD_MARKER_FILE, "line": marker_line} if marker_line else {}
        name, wanted = hold["approval_env"], hold["approval_value"]
        value = ctx.env.get(name, "")
        if value == "":
            report.add(
                "STORE_ACCOUNT_HOLD",
                f"This repository is under the store-account hold {hold['hold']} ({hold['issue']}). "
                f"Nothing may be uploaded until the operator approves this run with {name}={wanted}.",
                **where,
            )
            return EXIT_REFUSED
        if value != wanted:
            report.add(
                "STORE_ACCOUNT_APPROVAL_VALUE_INVALID",
                f"{name} is set to {value!r}. The only value that approves an upload under "
                f"{hold['hold']} is exactly {wanted!r}.",
                **where,
            )
            return EXIT_REFUSED
        report.result["hold_approved"] = True

    if args.export_options is None:
        if args.target == "internal":
            raise GuardInputError("--export-options is required for an internal upload")
    else:
        options = load_plist(args.export_options, ctx)
        internal_only = options.get(EXPORT_OPTIONS_INTERNAL_KEY) is True
        report.result["internal_testing_only"] = internal_only
        if args.target == "internal" and not internal_only:
            report.add(
                "EXPORT_OPTIONS_NOT_INTERNAL_ONLY",
                f"{EXPORT_OPTIONS_INTERNAL_KEY} must be true in the export options, so the build "
                "cannot be promoted beyond Internal TestFlight.",
                path=args.export_options,
            )
    telemetry_off = ctx.env.get(ASC_TELEMETRY_ENV) == ASC_TELEMETRY_VALUE
    report.result["asc_telemetry_disabled"] = telemetry_off
    if not telemetry_off:
        report.add(
            "ASC_TELEMETRY_ENABLED",
            f"Set {ASC_TELEMETRY_ENV}={ASC_TELEMETRY_VALUE} before running asc.",
        )
    return EXIT_FAIL if report.findings else EXIT_PASS


# --- artifact-check ----------------------------------------------------------


def single_app(parent: Path, label: str) -> Path:
    apps = sorted(path for path in parent.glob("*.app") if path.is_dir())
    if not apps:
        raise GuardInputError(f"{label} holds no .app bundle under {parent.name}/", path=str(parent))
    return apps[0]


def app_info_plist(app: Path) -> tuple[Path, bool]:
    """The bundle's Info.plist, and whether the bundle is a macOS one."""
    macos_plist = app / "Contents" / "Info.plist"
    if macos_plist.is_file():
        return macos_plist, True
    return app / "Info.plist", False


def ipa_info_plist(path: str) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(path) as archive:
            names = sorted(
                name for name in archive.namelist()
                if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", name)
            )
            if not names:
                raise GuardInputError(f"{path} has no Payload/*.app/Info.plist", path=path)
            return parse_plist(archive.read(names[0]), f"{path}:{names[0]}")
    except (OSError, zipfile.BadZipFile) as exc:
        raise GuardInputError(f"{path} is not a readable .ipa: {exc}", path=path) from exc


def check_sdk(info: Mapping[str, Any], report: Report, path: str) -> dict[str, Any]:
    platform_version = str(info.get("DTPlatformVersion", ""))
    sdk_name = str(info.get("DTSDKName", ""))
    platform_major = re.match(r"\d+", platform_version)
    if platform_major is None or int(platform_major.group()) < MINIMUM_SDK_MAJOR:
        report.add(
            "SDK_BELOW_FLOOR",
            f"DTPlatformVersion is {platform_version or 'missing'}; the build must use "
            f"SDK {MINIMUM_SDK_MAJOR} or later.",
            path=path,
        )
    named = SDK_NAME_PATTERN.match(sdk_name)
    if named is None:
        report.add(
            "SDK_NAME_UNRECOGNIZED",
            f"DTSDKName is {sdk_name or 'missing'}, which names no known Apple SDK.",
            path=path,
        )
    elif int(named.group(2)) < MINIMUM_SDK_MAJOR:
        report.add(
            "SDK_BELOW_FLOOR",
            f"DTSDKName is {sdk_name}; the build must link SDK {MINIMUM_SDK_MAJOR} or later.",
            path=path,
        )
    return {
        "dt_platform_version": platform_version or None,
        "dt_sdk_name": sdk_name or None,
        "minimum_major": MINIMUM_SDK_MAJOR,
    }


def quarantine_present(path: str, ctx: Context) -> bool:
    """True when any file under the path carries the quarantine attribute.

    `xattr -r -p` prints one stdout line for each file that has the attribute.
    Apple's current xattr (file_cmds, xattr.c) also prints one "No such xattr"
    line on stderr for each file that lacks it and then exits 1, so neither of
    those means trouble. Any other stderr line is a file the tool could not
    inspect, and so is a failure with no explanation. The answer is then
    unknown, which is not the same as "absent".
    """
    done = ctx.run(["xattr", "-r", "-p", QUARANTINE_ATTRIBUTE, path])
    if str(done.stdout or "").strip():
        return True
    lines = [line.strip() for line in str(done.stderr or "").splitlines() if line.strip()]
    problems = [line for line in lines if "No such xattr" not in line]
    if problems or (done.returncode != 0 and not lines):
        detail = "; ".join(problems[:3]) or f"xattr exited {done.returncode} without saying why"
        raise GuardInputError(
            f"The quarantine check on {path} is incomplete: {detail}",
            code="QUARANTINE_CHECK_INCOMPLETE",
            path=path,
        )
    return False


def check_quarantine(path: str, strip: bool, ctx: Context, report: Report) -> str:
    # Stays in the result when an inspection below fails; the caller replaces it otherwise.
    report.result["quarantine"] = "incomplete"
    if not quarantine_present(path, ctx):
        return "absent"
    after = ". Run again with --strip-quarantine."
    if strip:
        removal = ctx.run(["xattr", "-dr", QUARANTINE_ATTRIBUTE, path])
        if not quarantine_present(path, ctx):
            return "stripped"
        errors = str(removal.stderr or "").strip().splitlines()
        after = f" after the strip ({errors[0].strip()})." if errors else " after the strip."
    report.add("QUARANTINE_PRESENT", f"{path} carries {QUARANTINE_ATTRIBUTE}{after}", path=path)
    return "present"


def cmd_artifact_check(args: argparse.Namespace, ctx: Context, report: Report) -> int:
    result = report.result
    if args.pkg:
        if not Path(args.pkg).is_file():
            raise GuardInputError(f"{args.pkg} is not a file", path=args.pkg)
        # A flat installer package has no Info.plist the standard library can read.
        result.update({"artifact": args.pkg, "kind": "pkg", "sdk": "not_applicable"})
        result["quarantine"] = check_quarantine(args.pkg, args.strip_quarantine, ctx, report)
    elif args.ipa:
        result.update({"artifact": args.ipa, "kind": "ipa"})
        result["sdk"] = check_sdk(ipa_info_plist(args.ipa), report, args.ipa)
        result["quarantine"] = "not_applicable"
    else:
        given = args.app or args.archive
        result.update({"artifact": given, "kind": "app" if args.app else "archive"})
        if not Path(given).is_dir():
            raise GuardInputError(f"{given} is not a directory", path=given)
        app = Path(given)
        if args.archive:
            app = single_app(app / "Products" / "Applications", given)
        plist_path, is_macos = app_info_plist(app)
        result["sdk"] = check_sdk(load_plist(str(plist_path), ctx), report, str(plist_path))
        if is_macos:
            result["quarantine"] = check_quarantine(str(app), args.strip_quarantine, ctx, report)
        else:
            result["quarantine"] = "not_applicable"
    return EXIT_FAIL if report.findings else EXIT_PASS


# --- p8-leftover -------------------------------------------------------------


def directory_names(directory: str) -> list[str] | None:
    """The entry names in a directory, or None when the directory does not exist.

    os.scandir raises when a directory cannot be read. Path.glob does not: it
    yields nothing, which would read as "no key files here".
    """
    try:
        with os.scandir(directory) as entries:
            return [entry.name for entry in entries]
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise GuardInputError(
            f"cannot list {directory} ({exc.strerror or exc}), so leftover key files cannot be "
            "ruled out",
            path=directory,
        ) from exc


def cmd_p8_leftover(args: argparse.Namespace, ctx: Context, report: Report) -> int:
    explicit = bool(args.scan_dir)
    candidates = list(args.scan_dir) if explicit else [
        ctx.env.get("TMPDIR", "") if entry == "$TMPDIR" else entry for entry in P8_SCAN_DIRS
    ]
    scanned: dict[str, list[str]] = {}
    for candidate in candidates:
        names = directory_names(os.path.realpath(candidate)) if candidate else None
        if names is None:
            if explicit:
                raise GuardInputError(f"--scan-dir {candidate!r} does not exist", path=candidate)
            continue  # TMPDIR is unset, or this machine has no such default folder
        scanned.setdefault(os.path.realpath(candidate), names)
    if not scanned:
        raise GuardInputError(
            "None of the default scan directories exists, so nothing was checked. "
            "Give --scan-dir DIR."
        )
    directories = list(scanned)
    leftovers = sorted(
        os.path.join(folder, name)
        for folder, names in scanned.items()
        for name in names
        if fnmatch.fnmatchcase(name, P8_GLOB)
    )
    for leftover in leftovers:
        report.add(
            "P8_LEFTOVER",
            "A temporary App Store Connect key file was left behind. Delete it and find the "
            "command that did not clean up.",
            path=leftover,
        )
    report.result.update(
        {"scan_dirs": directories, "count": len(leftovers), "leftovers": leftovers}
    )
    return EXIT_FAIL if leftovers else EXIT_PASS


# --- receipt-check -----------------------------------------------------------


def cmd_receipt_check(args: argparse.Namespace, ctx: Context, report: Report) -> int:
    receipt = load_json_object(args.receipt, ctx)
    states = as_dict(receipt.get("states"))
    archive = as_dict(states.get("signed_archive_and_ipa_created"))
    upload = as_dict(states.get("upload_accepted"))
    processing = as_dict(states.get("processing_state_valid"))
    group = as_dict(states.get("attached_to_internal_group"))
    build_id = upload.get("build_id")
    path = args.receipt

    if archive.get("ok") is not True:
        report.add("RECEIPT_STATE_NOT_OK", "The signed archive and .ipa were not created.", path=path)
    if upload.get("ok") is not True or not (isinstance(build_id, str) and build_id):
        report.add(
            "RECEIPT_STATE_NOT_OK", "The upload was not accepted with a build id.", path=path
        )
    if processing.get("ok") is not True or processing.get("processing_state") != "VALID":
        report.add(
            "RECEIPT_PROCESSING_NOT_VALID",
            f"processing_state is {processing.get('processing_state')!r}; it must be 'VALID'.",
            path=path,
        )
    if group.get("ok") is not True or group.get("attachment") not in INTERNAL_GROUP_ATTACHMENTS:
        report.add(
            "RECEIPT_GROUP_NOT_ATTACHED",
            f"The build is not confirmed in the Internal group (attachment "
            f"{group.get('attachment')!r}).",
            path=path,
        )
    if receipt.get("status") != RECEIPT_READY_STATUS:
        report.add(
            "RECEIPT_STATE_NOT_OK",
            f"status is {receipt.get('status')!r}; it must be {RECEIPT_READY_STATUS!r}.",
            path=path,
        )
    report.result.update(
        {
            "receipt": path,
            "status": receipt.get("status"),
            "build_id": build_id,
            "processing_state": processing.get("processing_state"),
            "attachment": group.get("attachment"),
        }
    )
    return EXIT_FAIL if report.findings else EXIT_PASS


# --- pre-ci-route ------------------------------------------------------------


def cloud_ci_refusal(env: Mapping[str, str]) -> str | None:
    for name in CLOUD_CI_ENV_ANY:
        if env.get(name, "") != "":
            return f"{name} is set, so this is cloud CI."
    if env.get("CI", "") in CI_ENV_TRUTHY and env.get(PRE_CI_LOCAL_OPT_IN_ENV) != "1":
        return (
            f"CI={env['CI']} is set. Set {PRE_CI_LOCAL_OPT_IN_ENV}=1 only if this is a local machine."
        )
    return None


def cmd_pre_ci_route(args: argparse.Namespace, ctx: Context, report: Report) -> int:
    refusal = cloud_ci_refusal(ctx.env)
    if refusal:
        report.add(
            "CLOUD_CI_REFUSED",
            f"Pre-CI and Liquid visual review run only on a local machine. {refusal}",
        )
        return EXIT_REFUSED

    unavailable = set()
    for given in args.unavailable:
        if given not in HOST_ALIASES:
            raise GuardInputError(
                f"--unavailable {given} is not a Pre-CI host; use one of {', '.join(SIM_HOST_ORDER)}"
            )
        unavailable.add(HOST_ALIASES[given])
    mini_ready = MAC_MINI_SSH_HOST not in unavailable
    if args.probe:
        probe = load_probe(args.probe, ctx)
        simulator = as_dict(probe.get("envs")).get(SIMULATOR_ENV_TAG)
        if simulator != "ok" or not probe["host_guard_ok"]:
            mini_ready = False

    liquid_allowed = not args.no_liquid
    result: dict[str, Any] = {
        "host": None,
        "host_kind": None,
        "guest_lock": None,
        "serial": False,
        "axe_tap_style": AXE_TAP_STYLE,
        "liquid": {
            "allowed": liquid_allowed,
            "rubric_profile": "illustrated-canvas" if args.illustrated_canvas else "default",
            "drop_checks": list(ILLUSTRATED_CANVAS_DROP_CHECKS) if args.illustrated_canvas else [],
            "pass_floor": LIQUID_PASS_FLOOR,
        },
    }
    report.result.update(result)
    if mini_ready:
        report.result.update({"host": MAC_MINI_SSH_HOST, "host_kind": "bare-metal"})
        return EXIT_PASS
    if UTM_GUEST_HOST not in unavailable:
        report.result.update(
            {"host": UTM_GUEST_HOST, "host_kind": "utm-guest", "guest_lock": GUEST_RUNNER_LOCK,
             "serial": True}
        )
        return EXIT_PASS
    report.add(
        "NO_PRE_CI_HOST",
        f"Neither {MAC_MINI_SSH_HOST} nor {UTM_GUEST_HOST} can run the Simulator checks now. "
        "Ask the operator which host to free.",
    )
    return EXIT_BLOCKED


# --- xcode-cloud-lint --------------------------------------------------------


def array_entries(text: str, name: str) -> tuple[list[str], int] | None:
    """The entries of a bash array assignment and its line, or None when absent.

    Device names contain parentheses ("iPad (A16)"), so the closing parenthesis
    is found by walking the text and skipping quoted spans.
    """
    match = re.search(rf"^[ \t]*(?:\w+[ \t]+(?:-\w+[ \t]+)*)?{re.escape(name)}=\(", text, re.MULTILINE)
    if match is None:
        return None
    quote = ""
    index = match.end()
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\" and quote == '"':
                index += 1
            elif char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == ")":
            break
        index += 1
    else:
        return None
    try:
        entries = shlex.split(text[match.end():index], comments=True)
    except ValueError:
        return None
    return entries, text.count("\n", 0, match.start()) + 1


DESTINATION_ENV = "CI_TEST_DESTINATION_DEVICE_TYPE"
QUOTED_SPAN = re.compile(r'"(?:\\.|[^"\\])*"|\'[^\']*\'')
SHELL_OPENERS = frozenset({"if", "for", "while", "until", "select", "case", "{"})
SHELL_CLOSERS = frozenset({"fi", "done", "esac", "}"})
SHELL_ASSIGNMENT = re.compile(r"(?:^|[\s;(])([A-Za-z_]\w*)=")
FUNCTION_START = re.compile(r"\s*(?:function\s+([A-Za-z_]\w*)|([A-Za-z_]\w*)\s*\(\s*\))")
EXIT_NONZERO = re.compile(r"\bexit\s+[1-9]\d*\b")
TIME_SOURCE = re.compile(r"\bSECONDS\b|\bdate\s+\+%s")


@dataclass
class ShellStatement:
    """One top-level statement of a script: a single command, or a whole block."""

    text: str  # as written, continuation lines joined
    lines: list[str]  # the same lines with quoted text and trailing comments removed
    words: list[str]
    defines: str | None  # the function this statement defines, if it defines one

    @property
    def bare(self) -> str:
        return "\n".join(self.lines)


def shell_statements(numbered: list[tuple[int, str]]) -> list[ShellStatement] | None:
    """Split script lines into top-level statements, or None when blocks do not balance.

    This counts block keywords; it is not a shell parser. It follows if/fi,
    loops, case, and braces well enough to keep a guard block in one piece, so
    a check can ask whether the block that tests a value also stops the run.
    """
    logical: list[str] = []
    for _, line in numbered:
        if logical and logical[-1].endswith("\\"):
            logical[-1] = f"{logical[-1][:-1]} {line.strip()}"
        else:
            logical.append(line)

    statements: list[ShellStatement] = []
    raw: list[str] = []
    bare: list[str] = []
    words: list[str] = []
    depth = 0
    for line in logical:
        stripped = re.sub(r"(^|\s)#.*$", "", QUOTED_SPAN.sub('""', line))
        line_words = [word for word in re.split(r"[\s;]+", stripped) if word]
        if not line_words and not raw:
            continue
        for word in line_words:
            if word in SHELL_OPENERS or word.endswith("){"):
                depth += 1
            elif word in SHELL_CLOSERS:
                depth -= 1
        if depth < 0:
            return None
        raw.append(line)
        bare.append(stripped)
        words.extend(line_words)
        if depth == 0:
            defined = FUNCTION_START.match(bare[0])
            statements.append(
                ShellStatement(
                    text="\n".join(raw),
                    lines=bare,
                    words=words,
                    defines=(defined.group(1) or defined.group(2)) if defined else None,
                )
            )
            raw, bare, words = [], [], []
    return None if raw else statements


def exiting_functions(statements: list[ShellStatement]) -> set[str]:
    """Names of functions that end the script with a non-zero status, directly or by a call."""
    exiting: set[str] = set()
    while True:
        found = {
            statement.defines
            for statement in statements
            if statement.defines
            and statement.defines not in exiting
            and (EXIT_NONZERO.search(statement.bare) or exiting.intersection(statement.words))
        }
        if not found:
            return exiting
        exiting |= found


def reads_variable(text: str, names: set[str]) -> bool:
    return any(re.search(rf"\$\{{?{re.escape(name)}\b", text) for name in names)


def compares_with_budget(statement: ShellStatement, time_names: set[str]) -> bool:
    """True when the statement compares an elapsed-time value with budget_seconds numerically.

    Only (( ... )) with a comparison operator and [ ... ] or [[ ... ]] with
    -gt, -ge, -lt, or -le count. A bare > or < elsewhere is a redirection.
    """

    def timed(expression: str) -> bool:
        return bool(TIME_SOURCE.search(expression)) or any(
            re.search(rf"\b{re.escape(name)}\b", expression) for name in time_names
        )

    for expression in re.findall(r"\(\((.*?)\)\)", statement.bare, re.DOTALL):
        if (
            re.search(r"\bbudget_seconds\b", expression)
            and re.search(r"(?<![<>])(?:<=|>=|<|>)(?![<>])", expression)
            and timed(expression)
        ):
            return True
    # Operands inside a test are usually quoted, so this reads the text as written.
    for expression in re.findall(r"\[\[?\s(.*?)\s\]", statement.text, re.DOTALL):
        if (
            re.search(r"\bbudget_seconds\b", expression)
            and re.search(r"\s-(?:gt|ge|lt|le)\s", expression)
            and timed(expression)
        ):
            return True
    return False


def lint_post_clone(path: str, report: Report) -> dict[str, Any]:
    text = read_bytes(path).decode("utf-8", errors="replace")
    numbered = [
        (number, line)
        for number, line in enumerate(text.splitlines(), start=1)
        if not line.lstrip().startswith("#")
    ]
    before = len(report.findings)

    def first_line(pattern: str) -> int | None:
        return next((number for number, line in numbered if re.search(pattern, line)), None)

    if first_line(r"^\s*set -euo pipefail\b") is None:
        report.add(
            "XC_POST_CLONE_NOT_STRICT", "The script must run under `set -euo pipefail`.", path=path
        )

    devices: list[str] = []
    array = array_entries(text, "allowed_test_devices")
    if array is None:
        report.add(
            "XC_DESTINATIONS_OVER_CAP",
            "The script must define allowed_test_devices=( ... ) with one or two Simulator devices.",
            path=path,
        )
    else:
        devices, array_line = array
        if not 1 <= len(devices) <= XC_MAX_PR_DESTINATIONS:
            report.add(
                "XC_DESTINATIONS_OVER_CAP",
                f"allowed_test_devices lists {len(devices)} devices; pull request tests may use "
                f"at most {XC_MAX_PR_DESTINATIONS}.",
                path=path,
                line=array_line,
            )

    parsed = shell_statements(numbered)
    statements = parsed or []
    exiting = exiting_functions(statements)

    def stops_the_run(statement: ShellStatement) -> bool:
        """The statement can exit non-zero, and it runs: a function nobody calls does not."""
        exits = bool(EXIT_NONZERO.search(statement.bare) or exiting.intersection(statement.words))
        called = statement.defines is None or any(
            statement.defines in other.words for other in statements if other is not statement
        )
        return exits and called

    # The device guard is every statement that reads the destination, or a value
    # set while reading it (the usual `allowed=true` flag).
    guard_names = {DESTINATION_ENV}
    while True:
        grown = set(guard_names)
        for statement in statements:
            if reads_variable(statement.text, guard_names):
                grown.update(SHELL_ASSIGNMENT.findall(statement.bare))
        if grown == guard_names:
            break
        guard_names = grown
    guard = [statement for statement in statements if reads_variable(statement.text, guard_names)]
    if parsed is None:
        missing = "The lint could not follow the script's if, loop, case, and brace blocks."
    elif not any(re.search(r"==|!=|=~", statement.bare) for statement in guard):
        missing = f"The script never compares {DESTINATION_ENV} with anything."
    elif not any(
        re.search(r"\$\{allowed_test_devices\[[@*]\]", statement.text) for statement in guard
    ):
        missing = f"The script does not check {DESTINATION_ENV} against allowed_test_devices."
    elif not any(stops_the_run(statement) for statement in guard):
        missing = "The script never exits non-zero for a device outside allowed_test_devices."
    else:
        missing = ""
    if missing:
        report.add(
            "XC_DESTINATION_GUARD_MISSING",
            f"{missing} It must compare {DESTINATION_ENV} with allowed_test_devices and stop the "
            "run with a non-zero exit on any other device.",
            path=path,
        )

    budget: int | None = None
    budget_line = first_line(r"\bbudget_seconds=[\"']?\d+[\"']?\s*(#.*)?$")
    if budget_line is not None:
        assigned = dict(numbered)[budget_line]
        budget = int(re.search(r"budget_seconds=[\"']?(\d+)", assigned).group(1))  # type: ignore[union-attr]
    # A value is elapsed time when it is set from the clock, or from a value that was.
    time_names: set[str] = set()
    while True:
        grown = set(time_names)
        for statement in statements:
            for line in statement.lines:
                if TIME_SOURCE.search(line) or any(
                    re.search(rf"\b{re.escape(name)}\b", line) for name in time_names
                ):
                    grown.update(SHELL_ASSIGNMENT.findall(line))
        if grown == time_names:
            break
        time_names = grown
    enforced = any(
        compares_with_budget(statement, time_names) and stops_the_run(statement)
        for statement in statements
    )
    if budget is None or budget > XC_POST_CLONE_BUDGET_MAX or not enforced:
        if budget is None:
            reason = "The script sets no fixed budget_seconds=<N>."
        elif budget > XC_POST_CLONE_BUDGET_MAX:
            reason = f"budget_seconds is {budget}."
        elif parsed is None:
            reason = "The lint could not follow the script's if, loop, case, and brace blocks."
        else:
            reason = (
                "The script never exits non-zero when elapsed time is compared with budget_seconds."
            )
        report.add(
            "XC_POST_CLONE_BUDGET_OVER",
            f"{reason} The post-clone step must stop with a non-zero exit when it runs longer than "
            f"a budget of {XC_POST_CLONE_BUDGET_MAX} seconds or less.",
            path=path,
            line=budget_line,
        )

    brew_line = first_line(r"\bbrew\s+(re)?install\b")
    if brew_line is not None:
        report.add(
            "XC_POST_CLONE_BREW_INSTALL",
            "The post-clone step must not install Homebrew packages; it runs once per action.",
            path=path,
            line=brew_line,
        )
    return {
        "path": path,
        "allowed_test_devices": devices,
        "budget_seconds": budget,
        "status": "fail" if len(report.findings) > before else "pass",
    }


def cmd_xcode_cloud_lint(args: argparse.Namespace, ctx: Context, report: Report) -> int:
    paths = list(args.post_clone)
    if args.repo is not None:
        repo = Path(args.repo)
        if not repo.is_dir():
            raise GuardInputError(f"--repo {args.repo} is not a directory", path=args.repo)
        paths.extend(str(path) for path in sorted(repo.glob(XC_POST_CLONE_GLOB)) if path.is_file())
    elif not paths:
        raise GuardInputError("give --post-clone PATH (repeatable) or --repo PATH")
    scripts = [lint_post_clone(path, report) for path in paths]
    # A repository with no script is not onboarded to Xcode Cloud. That is not a failure.
    status = "not_onboarded" if not scripts else ("fail" if report.findings else "pass")
    report.result.update({"scripts": scripts, "status": status})
    return EXIT_FAIL if report.findings else EXIT_PASS


# --- device-lab --------------------------------------------------------------


def probe_target(probe: Mapping[str, Any], tag: str) -> dict[str, Any]:
    status = as_dict(probe.get("envs")).get(tag)
    checks = as_dict(probe.get("checks"))
    check = as_dict(checks.get(PROBE_ENV_CHECKS[tag])) or as_dict(checks.get(tag))
    if not isinstance(status, str):
        status, check = "error", {"reason": "not_reported"}
    if status == "ok":
        return {"env": tag, "status": "ok", "reason": "", "action": "", "satisfied_by": None}
    return {
        "env": tag,
        "status": status,
        "reason": str(check.get("reason") or status),
        "action": str(
            check.get("action")
            or f"Make {tag} ready on the bench, then run mac-mini-bench-probe --json again."
        ),
        "satisfied_by": None,
    }


def cmd_device_lab(args: argparse.Namespace, ctx: Context, report: Report) -> int:
    probe = load_probe(args.probe, ctx)
    targets = [probe_target(probe, tag) for tag in dict.fromkeys(args.require)]
    blocked: list[dict[str, Any]] = []
    needed: list[dict[str, Any]] = []

    guard_breached = not probe["host_guard_ok"]
    if guard_breached:
        # Name the host check the probe reports as failing. When it reports none,
        # say so once instead of blaming every host check.
        envs = as_dict(probe.get("envs"))
        breaches = [
            probe_target(probe, tag)
            for tag in PROBE_HOST_TAGS
            if isinstance(envs.get(tag), str) and envs[tag] != "ok"
        ] or [
            {"env": "host:guard", "reason": "host_guard_breach",
             "action": "Clear the host guard breach the probe reports, then run it again."}
        ]
        for breach in breaches:
            report.add(
                "HOST_GUARD_BREACH",
                f"The bench host guard is breached ({breach['env']} {breach['reason']}), so no "
                f"target may run. {breach['action']}",
                path=args.probe,
            )
            blocked.append(breach)
            needed.append(
                {"identifier": f"{breach['env']}:{breach['reason']}", "kind": "hardware",
                 "question": breach["action"], "choices": ["resolved", "hold"]}
            )

    for target in targets:
        if target["status"] == "ok":
            # A Simulator result never stands in for a device: only the tag's own status counts.
            if not guard_breached and target["env"] in PHYSICAL_ENV_TAGS:
                target["satisfied_by"] = "physical"
            continue
        report.add(
            HARDWARE_FINDING_CODES.get(target["status"], "HARDWARE_ERROR"),
            f"{target['env']} is {target['status']} ({target['reason']}). {target['action']}",
            path=args.probe,
        )
        blocked.append(target)
        needed.append(
            {"identifier": f"{target['env']}:{target['reason']}", "kind": "hardware",
             "question": target["action"], "choices": ["unlocked", "hold"]}
        )

    board_state = None
    if blocked:
        reasons = "; ".join(f"{item['env']} {item['reason']}" for item in blocked)
        board_state = f"Verify / Blocked ({reasons})"
    report.result.update(
        {"board_state": board_state, "targets": targets, "needed_inputs": needed}
    )
    return EXIT_BLOCKED if blocked else EXIT_PASS


# --- command line ------------------------------------------------------------


class GuardArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise GuardInputError(message, code="USAGE_ERROR")


COMMANDS: dict[str, Callable[[argparse.Namespace, Context, Report], int]] = {
    "release-preflight": cmd_release_preflight,
    "artifact-check": cmd_artifact_check,
    "p8-leftover": cmd_p8_leftover,
    "receipt-check": cmd_receipt_check,
    "pre-ci-route": cmd_pre_ci_route,
    "xcode-cloud-lint": cmd_xcode_cloud_lint,
    "device-lab": cmd_device_lab,
}


def build_parser() -> argparse.ArgumentParser:
    parser = GuardArgumentParser(
        prog="apple_delivery_guard.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object on stdout")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=GuardArgumentParser)

    def command(name: str, summary: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=summary, description=summary)
        sub.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                         help="print one JSON object on stdout")
        return sub

    sub = command("release-preflight", "Refuse an upload that lacks an approval or a safe setting.")
    sub.add_argument("--repo", default=".", help="repository checkout (default: .)")
    sub.add_argument("--export-options", metavar="PATH", help="the ExportOptions property list")
    sub.add_argument("--target", choices=("internal", "external", "app-store"), default="internal")
    sub.add_argument("--group", metavar="NAME", help="the TestFlight group, recorded in the result")
    sub.add_argument("--confirm-external", action="store_true")
    sub.add_argument("--confirm-app-store-review", action="store_true")
    sub.add_argument("--new-app-record", action="store_true",
                     help="declare that this run would create an App Store Connect app")
    sub.add_argument("--confirm-new-app-record", action="store_true")

    sub = command("artifact-check", "Check the SDK floor and the quarantine flag on one artifact.")
    artifact = sub.add_mutually_exclusive_group(required=True)
    artifact.add_argument("--app", metavar="PATH")
    artifact.add_argument("--ipa", metavar="PATH")
    artifact.add_argument("--archive", metavar="PATH")
    artifact.add_argument("--pkg", metavar="PATH")
    sub.add_argument("--strip-quarantine", action="store_true",
                     help="macOS bundles only: remove the quarantine flag, then check again")

    sub = command("p8-leftover", "Fail when a temporary asc-*.p8 key file is left behind.")
    sub.add_argument("--scan-dir", action="append", default=[], metavar="DIR",
                     help="repeatable (default: /tmp and $TMPDIR)")

    sub = command("receipt-check", "Check the four Internal TestFlight states in a release receipt.")
    sub.add_argument("--receipt", required=True, metavar="PATH")

    sub = command("pre-ci-route", "Choose the Simulator host and say whether Liquid may run.")
    sub.add_argument("--probe", metavar="PATH", help="mac-mini-bench-probe JSON, or - for stdin")
    sub.add_argument("--unavailable", action="append", default=[], metavar="HOST",
                     help="repeatable: a host found busy or unreachable")
    sub.add_argument("--illustrated-canvas", action="store_true",
                     help="use the Liquid rubric profile for illustrated, full-bleed canvases")
    sub.add_argument("--no-liquid", action="store_true")

    sub = command("xcode-cloud-lint", "Lint ci_post_clone.sh for the device cap and a lean budget.")
    sub.add_argument("--post-clone", action="append", default=[], metavar="PATH")
    sub.add_argument("--repo", metavar="PATH", help=f"find {XC_POST_CLONE_GLOB} under this checkout")

    sub = command("device-lab", "Report whether the required bench hardware is ready.")
    sub.add_argument("--probe", required=True, metavar="PATH",
                     help="mac-mini-bench-probe JSON, or - for stdin")
    sub.add_argument("--require", action="append", required=True, choices=PROBE_ENV_TAGS,
                     metavar="ENV_TAG", help="repeatable: " + ", ".join(PROBE_ENV_TAGS))
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    runner: Callable[..., Any] | None = None,
    stdin: TextIO | None = None,
) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    ctx = Context(env=os.environ if env is None else env, runner=runner, stdin=stdin)
    report = Report(command=next((item for item in arguments if item in COMMANDS), ""))
    as_json = "--json" in arguments
    try:
        args = build_parser().parse_args(arguments)
        as_json = args.json
        exit_code = COMMANDS[args.command](args, ctx, report)
    except SystemExit as exc:  # --help
        return exc.code if isinstance(exc.code, int) else EXIT_PASS
    except GuardInputError as exc:
        report.add(exc.code, str(exc), path=exc.path)
        exit_code = EXIT_USAGE
    except Exception as exc:  # fail closed with a structured answer, never a traceback
        report.add("INTERNAL_ERROR", f"{type(exc).__name__}: {exc}")
        exit_code = EXIT_USAGE

    outcome = OUTCOMES[exit_code]
    for finding in report.findings:
        where = f" [{finding['path']}]" if finding["path"] else ""
        print(f"{finding['code']}{where}: {finding['message']}", file=sys.stderr)
    print(f"apple-delivery-guard {report.command or '(no command)'}: {outcome}", file=sys.stderr)
    if as_json:
        print(json.dumps(report.envelope(exit_code), indent=2))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
