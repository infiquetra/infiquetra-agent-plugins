"""Read hook events and inspect shell syntax without executing the command."""

import json
import os
import re
import sys

MAX_EVENT_BYTES = 4 * 1024 * 1024
SHELL_TOOLS = {"Bash", "exec_command"}


def read_event():
    raw = sys.stdin.buffer.read(MAX_EVENT_BYTES + 1)
    if len(raw) > MAX_EVENT_BYTES:
        raise ValueError("tool payload exceeds the inspection limit")
    event = json.loads(raw)
    if not isinstance(event, dict):
        raise ValueError("expected a tool event object")
    tool = event.get("tool_name", event.get("toolName"))
    if not isinstance(tool, str):
        raise ValueError("tool event has no tool name")
    return tool.rsplit(".", 1)[-1], event.get("tool_input", event.get("toolInput")), event


def input_text(data, *keys):
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        for key in keys:
            if isinstance(data.get(key), str):
                return data[key]
    raise ValueError("tool input has no inspectable text")


def words(tokens):
    """Remove static shell prefixes, including environment assignments."""
    option_argument = False
    wrapper = ""
    for i, word in enumerate(tokens):
        if option_argument:
            option_argument = False
            continue
        name = os.path.basename(word)
        if name in {"command", "exec", "env", "sudo", "nohup"}:
            wrapper = name
            continue
        if word.startswith("-"):
            option_argument = ((wrapper == "sudo" and word in {"-u", "-g", "-h", "-p", "--user", "--group"})
                               or (wrapper == "env" and word in {"-u", "--unset"}))
            continue
        if (word in {"!", "{", "then", "do", "if", "elif", "while", "until", "time"}
                or re.match(r"^[A-Za-z_]\w*=", word)):
            continue
        return [name, *tokens[i + 1:]]
    return []


# Scan text in runs. Operators in quoted arguments stay data, while command
# substitutions inside double quotes still run locally (even in an ssh argument).
PLAIN = re.compile(r"""[^\s\\"'`$;&|()<>]+""")
DOUBLE = re.compile(r'[^"\\$`]+')
HEREDOC_EXPANSION = re.compile(r"\\.|\$\(|`", re.S)
OP = re.compile(r"&>>?|>>|>\||>&|<>|<<-|<<<|<<|<&|&&|\|\||[><;&|\n]")


def shell_command_string(argv):
    """Return the command-string operand, stopping at a script name or end of options."""
    options = iter(argv[1:])
    command_mode = False
    for option in options:
        if option in {"--", "-"}:
            return next(options, None) if command_mode else None
        if option in {"--rcfile", "--init-file"}:
            next(options, None)
        elif option.startswith("--"):
            continue
        elif option.startswith(("-", "+")) and len(option) > 1:
            flags = option[1:]
            for index, flag in enumerate(flags):
                if flag == "c":
                    command_mode = True
                if flag in "oO":
                    if argv[0] == "zsh" and flag == "o" and index + 1 < len(flags):
                        break  # zsh accepts an option name attached to -o.
                    next(options, None)
        else:
            return option if command_mode else None
    return None


def shell_commands(source, cwd="."):
    """Yield each command's arguments, output paths, here-documents and working directory."""
    pos = 0

    def scan(directory, end="", depth=0):
        nonlocal pos
        if depth >= 64:
            raise ValueError("shell nesting exceeds the inspection limit")
        argv, outputs, documents, pending_docs = [], [], [], []
        word, quoted, redirect = [], False, ""
        in_pipeline = False

        def finish_word():
            nonlocal quoted, redirect
            if not (word or quoted):
                return
            value = "".join(word)
            if redirect in {"<<", "<<-"}:
                pending_docs.append((value, redirect == "<<-", quoted))
            elif ">" in redirect and redirect != "<<<":
                outputs.append(value)
            elif not redirect:
                argv.append(value)
            word.clear()
            quoted = False
            redirect = ""

        def finish_command(persistent=True):
            nonlocal directory
            finish_word()
            if redirect:
                raise ValueError("missing redirection target")
            args = words(argv)
            result = args, outputs.copy(), documents.copy(), directory
            if persistent and not in_pipeline and args and args[0] in {"cd", "pushd"}:
                target = args[-1] if len(args) > 1 else "~"
                directory = os.path.join(directory, os.path.expanduser(os.path.expandvars(target)))
            argv.clear()
            outputs.clear()
            documents.clear()
            return result

        double = False
        while pos < len(source):
            c = source[pos]
            if not double and c == end:
                pos += 1
                yield finish_command()
                return
            if c == "\\":
                pos += 1
                if pos == len(source):
                    raise ValueError("incomplete shell escape")
                if double and source[pos] not in '`"\\$\n':
                    word.append("\\")
                if source[pos] != "\n":
                    word.append(source[pos])
                pos += 1
                continue
            if c == '"':
                double = not double
                quoted = True
                pos += 1
                continue
            process_sub = not double and source.startswith(("<(", ">("), pos)
            if c == "`" or source.startswith("$(", pos) or process_sub:
                pos += 1 if c == "`" else 2
                yield from scan(directory, "`" if c == "`" else ")", depth + 1)
                # Process substitution supplies one filename to the enclosing command.
                word.append(c + "(...)" if process_sub else "$(...)")
                continue
            if double:
                match = DOUBLE.match(source, pos)
            elif c == "'":
                stop = source.find("'", pos + 1)
                if stop < 0:
                    raise ValueError("unterminated shell quote")
                word.append(source[pos + 1:stop])
                quoted = True
                pos = stop + 1
                continue
            elif c == "#" and not word and not quoted:
                stop = source.find("\n", pos)
                pos = len(source) if stop < 0 else stop
                continue
            elif c == "(":
                pos += 1
                yield finish_command()
                yield from scan(directory, ")", depth + 1)
                continue
            elif c in " \t\r":
                finish_word()
                pos += 1
                continue
            elif op := OP.match(source, pos):
                operator = op.group()
                # In "cp source dest 2>log", 2 is a descriptor, not a cp operand.
                if operator[0] in "<>" and not quoted and "".join(word).isdecimal():
                    word.clear()
                finish_word()
                pos = op.end()
                if operator[0] in "<>" or operator.startswith("&>"):
                    if redirect:
                        raise ValueError("missing redirection target")
                    redirect = operator
                    continue
                if operator == "\n":
                    for delimiter, strip_tabs, literal in pending_docs:
                        start = pos
                        while pos <= len(source):
                            stop = source.find("\n", pos)
                            stop = stop if stop >= 0 else len(source)
                            line = source[pos:stop]
                            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                                body_end = pos
                                documents.append(source[start:body_end])
                                if not literal:
                                    # Only expansions execute in an unquoted here-document.
                                    pos = start
                                    while expansion := HEREDOC_EXPANSION.search(source, pos, body_end):
                                        pos = expansion.end()
                                        if expansion[0][0] != "\\":
                                            closing = ")" if expansion[0] == "$(" else "`"
                                            yield from scan(directory, closing, depth + 1)
                                pos = stop + 1
                                break
                            pos = stop + 1
                        else:
                            raise ValueError("unterminated here-document")
                    pending_docs.clear()
                yield finish_command(persistent=operator not in {"|", "&"})
                in_pipeline = operator == "|"
                continue
            else:
                match = PLAIN.match(source, pos)
            word.append(match.group() if match else c)
            pos = match.end() if match else pos + 1

        if end or double or pending_docs:
            raise ValueError("unterminated shell expression")
        yield finish_command()

    for argv, outputs, documents, directory in scan(cwd):
        yield argv, outputs, documents, directory
        if argv and argv[0] in {"bash", "sh", "zsh", "dash", "ksh"}:
            command = shell_command_string(argv)
            if command is not None:
                yield from shell_commands(command, directory)
