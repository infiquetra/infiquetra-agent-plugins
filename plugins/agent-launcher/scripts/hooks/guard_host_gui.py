#!/usr/bin/env python3
"""Keep GUI automation, screen captures and audio off the operator's Mac."""

import os
import sys

GUI_COMMANDS = {
    "screencapture", "afplay", "sox", "say", "rec", "play",
    "infiquetra-company", "mimir", "sovereign-circuit", "herdr-app",
}


def uses_gui(argv):
    import re

    command, *args = argv
    if command == "open":
        return any(re.match(r"^-[a-zA-Z]*[ab]", arg) or arg.endswith(".app")
                   or arg in {"--application", "--bundle-id"} for arg in args)
    if command == "osascript":
        # An external script or stdin is opaque to a pre-tool hook.
        if "-e" not in args:
            return True
        for flag, script in zip(args, args[1:]):
            if flag == "-e" and re.search(r"(?:^|\bthen)\s*beep\b", script, re.I | re.M):
                return True
        return re.search(r"\b(system events|click|keystroke|key code|activate|tell (?:app|application))\b",
                         " ".join(args), re.I) is not None
    return command in GUI_COMMANDS


def main(*, platform=None, hostname=None):
    if "--help" in sys.argv[1:]:
        print("usage: guard_host_gui.py < PreToolUse-event.json")
        return 0
    if (platform or sys.platform) != "darwin" or os.environ.get("INFIQUETRA_GUEST_VM") == "1":
        return 0
    if (hostname or os.uname().nodename).lower().startswith("macos-test-"):
        return 0
    from hook_shell import SHELL_TOOLS, input_text, read_event, shell_commands

    try:
        tool, data, _ = read_event()
        if tool not in SHELL_TOOLS:
            return 0
        for argv, _, _, _ in shell_commands(input_text(data, "command", "cmd")):
            if argv and uses_gui(argv):
                raise ValueError(f"{argv[0]} uses the operator's Mac desktop or audio")
    except (ValueError, OSError, RecursionError) as error:
        print(f"Host GUI guard: {error}. Run GUI work via ssh macos-test-02.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
