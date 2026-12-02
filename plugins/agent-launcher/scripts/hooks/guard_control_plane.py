#!/usr/bin/env python3
"""Block writes to harness configuration and unapproved destructive commands."""

import os
import re
import sys

from hook_shell import SHELL_TOOLS, input_text, read_event, shell_commands

DESTRUCTIVE = {
    "cdk": ("destroy",), "terraform": ("destroy",), "tofu": ("destroy",),
    "pvesh": ("delete",), "qm": ("destroy",), "pct": ("destroy",), "ceph": ("osd", "purge"),
}
# Options with a separate operand, scoped to the programs in the policy above.
PROXMOX_VALUES = {"--output-format", "-output-format"}
VALUE_OPTIONS = {
    "cdk": {"-a", "--app", "-c", "--context", "-o", "--output", "-p", "--plugin",
            "-r", "--role-arn", "--profile", "--build", "--proxy", "--ca-bundle-path",
            "--toolkit-stack-name", "--toolkit-bucket-name", "--outputs-file"},
    "ceph": {"-c", "--conf", "--cluster", "-n", "--name", "--id", "--user",
             "-k", "--keyring", "--keyfile", "-m", "--mon-host", "--mon_host",
             "-f", "--format", "-i", "--in-file", "-o", "--out-file"},
    "pvesh": PROXMOX_VALUES,
    "qm": PROXMOX_VALUES,
    "pct": PROXMOX_VALUES,
    "terraform": {"-chdir"},
    "tofu": {"-chdir"},
}
SWITCH_OPTIONS = {
    "cdk": {"-v", "--verbose", "--debug", "--trace", "--strict", "--color", "--no-color",
            "--lookups", "--no-lookups", "--ci", "--asset-metadata", "--path-metadata",
            "--notices", "--staging", "--version-reporting"},
    "ceph": {"-s", "--status", "--verbose", "--version"},
}
PATCH_PATH = re.compile(r"^\*\*\* (Add File|Delete File|Update File|Move to): (.+)$")


def protected(parts):
    return (any(part in {".claude", ".codex", ".mcp.json"} for part in parts)
            or (".git", "hooks") in zip(parts, parts[1:]))


def check_target(raw, cwd):
    candidate = os.path.join(cwd, os.path.expanduser(os.path.expandvars(raw)))
    if not protected(candidate.split(os.sep)):
        from pathlib import Path

        if not protected(Path(candidate).resolve(strict=False).parts):
            return
    raise ValueError(f"write to protected harness path {raw!r}")


def check_patch(patch, cwd):
    lines = patch.strip().splitlines()
    if not lines or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
        raise ValueError("malformed patch envelope")
    operation = None
    for line in lines[1:-1]:
        if match := PATCH_PATH.fullmatch(line):
            if match[1] == "Move to" and operation != "Update File":
                raise ValueError("patch move without an update")
            check_target(match[2], cwd)
            if match[2].strip() != match[2]:
                check_target(match[2].strip(), cwd)
            operation = "Update File" if match[1] == "Move to" else match[1]
        elif operation == "Add File" and line.startswith("+"):
            continue
        elif operation == "Update File" and (line.startswith((" ", "+", "-", "@@"))
                                              or line in {"", "*** End of File"}):
            continue
        else:
            raise ValueError("malformed patch line")


def file_targets(argv, cwd):
    command, *args = argv
    operands = [arg for arg in args if not arg.startswith("-")]
    if command in {"cp", "mv", "install", "ln"} and operands:
        target = operands[-1]
        for i, arg in enumerate(args):
            if arg in {"-t", "--target-directory"} and i + 1 < len(args):
                target = args[i + 1]
                break
            if arg.startswith("--target-directory="):
                target = arg.partition("=")[2]
                break
            if arg.startswith("-t") and len(arg) > 2:
                target = arg[2:]
                break
        yield target
        # A directory destination retains each source basename.
        if os.path.isdir(os.path.join(cwd, target)):
            for operand in operands:
                if operand != target:
                    yield os.path.join(target, os.path.basename(operand.rstrip("/")))
        if command == "mv":
            yield from operands
    elif command in {"tee", "touch", "mkdir", "rm", "rmdir", "unlink", "chmod", "chown", "truncate"}:
        yield from operands
    elif command == "sed" and any(arg.startswith("-i") for arg in args):
        yield from operands
    elif command == "dd":
        yield from (arg[3:] for arg in args if arg.startswith("of="))


def matches_subcommand(argv, subcommand):
    """Match the command position, allowing global options between command words."""
    values = VALUE_OPTIONS[argv[0]]
    switches = SWITCH_OPTIONS.get(argv[0], ())
    # Track the number of matching command words for each possible option arity.
    # Only the current and next argument need state, even for a long option list.
    progress = {0}
    taking_value = set()
    for index in range(1, len(argv)):
        arg = argv[index]
        following = taking_value
        taking_value = set()
        if arg == "--":
            for matched in progress:
                remaining = subcommand[matched:]
                if tuple(argv[index + 1:index + 1 + len(remaining)]) == remaining:
                    return True
        elif arg in values:
            taking_value.update(progress)
        elif arg in switches:
            if argv[0] == "cdk" and index + 1 < len(argv) and argv[index + 1] in {"true", "false"}:
                taking_value.update(progress)
            else:
                following.update(progress)
        elif arg.startswith("-"):
            following.update(progress)
            # An unrecognized option can be a switch or take a separate value.
            # Consider both arities until the first unambiguous command word.
            if "=" not in arg and not (len(arg) > 2 and arg[:2] in values):
                taking_value.update(progress)
        else:
            for matched in progress:
                if arg == subcommand[matched]:
                    if matched + 1 == len(subcommand):
                        return True
                    following.add(matched + 1)
        progress = following
        if not progress and not taking_value:
            break
    return False


def check_shell(command, cwd):
    allow_destructive = os.environ.get("INFIQUETRA_ALLOW_DESTRUCTIVE") == "1"
    for argv, outputs, documents, directory in shell_commands(command, cwd):
        for path in outputs:
            check_target(path, directory)
        if not argv:
            continue
        program = argv[0]
        subcommand = DESTRUCTIVE.get(program)
        if subcommand and not allow_destructive and matches_subcommand(argv, subcommand):
            raise ValueError(f"{program} {' '.join(subcommand)} requires parent-process "
                             "INFIQUETRA_ALLOW_DESTRUCTIVE=1")
        for target in file_targets(argv, directory):
            check_target(target, directory)
        if program == "apply_patch":
            patches = argv[1:] + documents
            if not patches:
                raise ValueError("cannot inspect patch input; use the apply_patch tool")
            for patch in patches:
                check_patch(patch, directory)


def main():
    if "--help" in sys.argv[1:]:
        print("usage: guard_control_plane.py < PreToolUse-event.json")
        return 0
    try:
        tool, data, event = read_event()
        cwd = event.get("cwd", ".")
        if tool in SHELL_TOOLS:
            if isinstance(data, dict) and data.get("workdir"):
                cwd = os.path.join(cwd, data["workdir"])
            check_shell(input_text(data, "command", "cmd"), cwd)
        elif tool == "apply_patch":
            check_patch(input_text(data, "command", "patch", "input"), cwd)
        elif tool in {"Write", "Edit", "MultiEdit"}:
            check_target(input_text(data, "file_path", "filePath", "path"), cwd)
    except (ValueError, TypeError, OSError, RuntimeError) as error:
        print(f"Control-plane guard: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
