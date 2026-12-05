#!/usr/bin/env python3
"""Plan isolated macOS guest operations or verify a local window capture."""

import argparse
import json
import math
import re
import shlex
import socket
import struct
import subprocess
import sys
import zlib
from datetime import UTC, datetime
from pathlib import Path

ALLOWED_GUESTS = frozenset({"macos-test-02", "macos-test-03"})
LOGICAL_SIZES = {(1440, 900), (1280, 800)}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def short_host(host):
    if not isinstance(host, str) or not host.strip():
        raise ValueError("Expected a nonempty hostname.")
    return host.strip().lower().split(".", 1)[0]


def check_guest(guest, hosts):
    if not isinstance(guest, str) or guest not in ALLOWED_GUESTS:
        raise ValueError("Choose macos-test-02 or macos-test-03.")
    if guest in {short_host(host) for host in hosts}:
        raise ValueError("The guest matches the host hostname.")


def lock_command(action, path, owner, host):
    # cd pins the directory for relative reads and removal across concurrent releases.
    qpath = shlex.quote(path)
    enter = f"[ ! -L {qpath} ] && cd {qpath} || exit 1"
    read = "[ ! -L owner.json ] && [ -f owner.json ] && cat owner.json"
    if action == "acquire":
        metadata = json.dumps(
            {
                "owner": owner,
                "host": host,
                "acquired_at_utc": datetime.now(UTC).isoformat(),
            }
        )
        return (
            f"umask 077\nif mkdir {qpath}; then\n"
            f"  {enter}\n"
            f"  printf '%s\\n' {shlex.quote(metadata)} > owner.tmp && mv owner.tmp owner.json\n"
            f"else\n  {enter}\n"
            "  [ -e owner.json ] || sleep 1\n"  # Let a concurrent mkdir winner publish the record.
            f"  {read} || echo 'Owner metadata unavailable.' >&2\n  exit 1\nfi"
        )
    if action == "status":
        return f"{enter}\n{read}"
    # plutil reads JSON on macOS. Never release on a parse error or missing owner.
    return (
        f"{enter}\n[ ! -L owner.json ] && [ -f owner.json ] || exit 1\n"
        "held=$(plutil -extract owner raw -expect string -o - owner.json) || exit 1\n"
        f'if [ "$held" != {shlex.quote(owner)} ]; then cat owner.json; exit 1; fi\n'
        "if [ \"$(ls -A)\" != owner.json ]; then echo 'Unexpected lock contents.' >&2; exit 1; fi\n"
        f"rm owner.json && rmdir {qpath}"
    )


def guest_argv(args, host):
    check_guest(args.guest, [host])
    if args.command == "start-guest":
        return ["utmctl", "start", "--hide", args.guest]
    if args.command == "stop-guest":
        return ["utmctl", "stop", args.guest]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", args.lock_name) or ".." in args.lock_name:
        raise ValueError("Use a lock name without slashes or '..', using letters, digits, . _ -.")
    owner = getattr(args, "owner", None)
    if owner is not None and (not owner.strip() or not owner.isprintable()):
        raise ValueError("Use a nonempty printable session ID for --owner.")
    script = lock_command(args.command, f"/tmp/{args.lock_name}.lock", owner, host)
    # Check the destination before touching its filesystem, even if an SSH alias drifts.
    guard = (
        f'[ "$(hostname -s)" = {args.guest} ] || {{ echo "Wrong guest hostname." >&2; exit 1; }}'
    )
    # SSH executes the command through the account's login shell. Run the body in POSIX sh.
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        args.guest,
        shlex.join(["/bin/sh", "-c", guard + "\n" + script]),
    ]


def png_size(stream):
    header = stream.read(33)
    if len(header) != 33 or header[:8] != PNG_SIGNATURE:
        raise ValueError("Missing or truncated PNG header.")
    length, kind, width, height, depth, color, compression, filtering, interlace, crc = (
        struct.unpack(">I4sIIBBBBBI", header[8:])
    )
    depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
    if (
        length != 13
        or kind != b"IHDR"
        or crc != zlib.crc32(header[12:29])
        or not (0 < width < 2**31 and 0 < height < 2**31)
        or depth not in depths.get(color, ())
        or compression
        or filtering
        or interlace > 1
    ):
        raise ValueError("Invalid PNG IHDR.")
    return width, height


def logical_size(value):
    if isinstance(value, dict):
        value = [value.get("width"), value.get("height")]
    elif isinstance(value, str):
        match = re.fullmatch(r"(\d+)x(\d+)", value)
        if match:
            value = [int(part) for part in match.groups()]
    if (
        not isinstance(value, list)
        or len(value) != 2
        or any(type(n) is not int for n in value)
        or tuple(value) not in LOGICAL_SIZES
    ):
        raise ValueError("logical_size must be 1440x900 or 1280x800.")
    return value


def verify_sidecar(args, local_host):
    with args.png.open("rb") as image, args.sidecar.open(encoding="utf-8") as stream:
        pixels = png_size(image)
        capture = json.load(stream)
    if not isinstance(capture, dict):
        raise ValueError("Expected a JSON object in the sidecar.")
    hosts = [local_host]
    if "host_hostname" in capture:
        hosts.append(capture["host_hostname"])
    if args.host_hostname is not None:
        hosts.append(args.host_hostname)
    check_guest(capture.get("guest_hostname"), hosts)
    size = logical_size(capture.get("logical_size"))
    scale = capture.get("backing_scale")
    if type(scale) not in (float, int) or scale <= 0 or not math.isfinite(scale):
        raise ValueError("backing_scale must be a positive finite number.")
    if tuple(round(n * scale) for n in size) != pixels:
        raise ValueError("PNG dimensions differ from logical_size times backing_scale.")
    sha = capture.get("git_sha")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]+", sha):
        raise ValueError("git_sha must be a nonempty hexadecimal string.")
    if type(capture.get("window_id")) is not int or capture["window_id"] <= 0:
        raise ValueError("window_id must be a positive integer.")
    return {"valid": True, "guest_hostname": capture["guest_hostname"], "pixel_size": pixels}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start-guest", "stop-guest", "acquire", "status", "release"):
        command = commands.add_parser(name)
        command.add_argument("--guest", required=True)
        if name in ("acquire", "status", "release"):
            command.add_argument("--lock-name", required=True)
        if name in ("acquire", "release"):
            command.add_argument("--owner", required=True)
        mode = command.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="print the plan (default)")
        mode.add_argument("--execute", action="store_true", help="run the planned command")
        command.add_argument("--json", action="store_true")
    verify = commands.add_parser("verify-sidecar")
    verify.add_argument("--png", type=Path, required=True)
    verify.add_argument("--sidecar", type=Path, required=True)
    verify.add_argument("--host-hostname")
    verify.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    host = socket.gethostname()
    code = 0
    if args.command == "verify-sidecar":
        try:
            report = verify_sidecar(args, host)
        except OSError as exc:
            report, code = {"valid": False, "error": str(exc)}, 2
        except (ValueError, OverflowError, RecursionError) as exc:
            report, code = {"valid": False, "error": str(exc)}, 1
    else:
        try:
            plan = guest_argv(args, host)
        except ValueError as exc:
            parser.error(str(exc))
        report = {"dry_run": not args.execute, "argv": plan}
        if args.execute:
            try:
                result = subprocess.run(plan, capture_output=True, text=True, check=False)
                report = {
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                    "returncode": result.returncode,
                }
                code = int(result.returncode != 0)
            except OSError as exc:
                report, code = {"error": str(exc)}, 1
    if args.json:
        print(json.dumps(report))
    elif "argv" in report:
        print(shlex.join(report["argv"]))
    elif "returncode" in report:
        sys.stdout.write(report["stdout"])
        sys.stderr.write(report["stderr"])
    elif "error" in report:
        print(report["error"], file=sys.stderr)
    else:
        print(f"Verified {report['guest_hostname']} capture at {report['pixel_size']}.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
