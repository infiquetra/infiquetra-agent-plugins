#!/usr/bin/env python3
"""Check Rust C-ABI panic boundaries and deterministic simulation sources."""

import argparse
import json
import re
from bisect import bisect_left
from pathlib import Path
from typing import NamedTuple


LEXEME = re.compile(
    r"(?P<space>\s+)|(?P<line>//[^\n]*)|(?P<block>/\*)"
    r'|(?P<raw>(?:br|cr|r)(?P<hashes>\#*)")'
    r'|(?P<string>[bc]?"(?:\\.|[^"\\])*")'
    r"|(?P<char>b?'(?:\\(?:u\{[\da-fA-F_]+\}|x[\da-fA-F]{2}|.)|[^'\\\n])')"
    r"|'\w+|(?:r\#)?\w+|::|->|=>|.",
    re.DOTALL,
)
COMMENT_DELIMITER = re.compile(r"/\*|\*/")
GUARD_ANNOTATION = re.compile(r"//\s*ffi-panic-guarded\b")


class Token(NamedTuple):
    value: str
    line: int


def block_comment_end(source: str, offset: int) -> int:
    depth = 1
    for delimiter in COMMENT_DELIMITER.finditer(source, offset):
        depth += 1 if delimiter[0] == "/*" else -1
        if depth == 0:
            return delimiter.end()
    raise ValueError("unterminated block comment")


def tokenize(source: str) -> tuple[list[Token], list[tuple[int, int]]]:
    tokens = []
    # Record each annotation between tokens, so a comment cannot guard a sibling body.
    annotations = []
    offset, line = 0, 1
    while offset < len(source):
        match = LEXEME.match(source, offset)
        end = match.end()
        kind = match.lastgroup
        value = match[0]
        if kind == "block":
            end = block_comment_end(source, end)
        elif kind == "line":
            if GUARD_ANNOTATION.match(value):
                annotations.append((len(tokens), line))
        elif kind != "space":
            if kind == "raw":
                terminator = '"' + match["hashes"]
                close = source.find(terminator, end)
                if close < 0:
                    raise ValueError(f"unterminated raw string on line {line}")
                end = close + len(terminator)
                value = "<literal>"
            elif kind in {"string", "char"} and value != '"C"':
                value = "<literal>"
            elif value == '"':
                raise ValueError(f"unterminated string on line {line}")
            tokens.append(Token(value, line))
        line += source.count("\n", offset, end)
        offset = end
    return tokens, annotations


def delimiter_pairs(tokens: list[Token]) -> dict[int, int]:
    pairs = {}
    stack = []
    closing = {")": "(", "]": "[", "}": "{"}
    for i, (value, line) in enumerate(tokens):
        if value in ("(", "[", "{"):
            stack.append(i)
        elif value in closing:
            if not stack or tokens[stack[-1]].value != closing[value]:
                raise ValueError(f"unmatched {value} on line {line}")
            opening = stack.pop()
            pairs[opening] = i
            pairs[i] = opening
    if stack:
        raise ValueError(f"unclosed delimiter on line {tokens[stack[-1]].line}")
    return pairs


def function_body(tokens: list[Token], pairs: dict[int, int], i: int) -> int | None:
    # Skip parameter lists, array types and const arguments before the actual body.
    angles = 0
    while i < len(tokens):
        value = tokens[i].value
        if value == ";" or value == "}":
            return None
        macro_argument = (
            i >= 2 and tokens[i - 1].value == "!" and tokens[i - 2].value.isidentifier()
        )
        if value == "{" and angles == 0 and not macro_argument:
            return i
        if value in ("(", "[", "{"):
            i = pairs[i]
        elif value == "<":
            angles += 1
        elif value == ">" and angles:
            angles -= 1
        i += 1
    return None


def has_annotation(tokens, annotations, pairs, extern, body, body_end) -> bool:
    start = extern
    while start and tokens[start - 1].value in {"pub", "const", "async", "unsafe"}:
        start -= 1
    if start and tokens[start - 1].value == ")":
        opening = pairs[start - 1]
        if opening and tokens[opening - 1].value == "pub":
            start = opening - 1
    first = bisect_left(annotations, (start, tokens[start].line - 1))
    for index in range(first, len(annotations)):
        slot, line = annotations[index]
        if slot == start and start and tokens[start - 1] in (Token("}", line), Token(";", line)):
            continue  # The annotation trails the preceding item.
        if slot <= body_end:
            return True
        return slot == body_end + 1 and line == tokens[body].line
    return False


def scan(path: Path, sim: bool, guards: set[str]) -> list[dict]:
    tokens, annotations = tokenize(path.read_text(encoding="utf-8"))
    pairs = delimiter_pairs(tokens)
    findings = []
    for i, (value, line) in enumerate(tokens):
        symbol = value.removeprefix("r#")
        if sim and symbol in {"HashMap", "HashSet"}:
            rule = "SIM_NONDETERMINISTIC_COLLECTION"
        elif sim and symbol == "thread_rng":
            rule = "SIM_NONDETERMINISTIC_SOURCE"
        elif (
            sim
            and symbol == "SystemTime"
            and i + 2 < len(tokens)
            and tokens[i + 1].value == "::"
            and tokens[i + 2].value.removeprefix("r#") == "now"
        ):
            rule, symbol = "SIM_NONDETERMINISTIC_SOURCE", "SystemTime::now"
        elif (
            value == "extern"
            and i + 3 < len(tokens)
            and tokens[i + 1].value == '"C"'
            and tokens[i + 2].value == "fn"
            and tokens[i + 3].value.removeprefix("r#").isidentifier()
        ):
            body = function_body(tokens, pairs, i + 4)
            if body is None:
                continue
            end = pairs[body]
            if has_annotation(tokens, annotations, pairs, i, body, end):
                continue
            if any(tokens[j].value.removeprefix("r#") in guards for j in range(body + 1, end)):
                continue
            rule, symbol = "FFI_UNGUARDED_EXTERN_C", tokens[i + 3].value
        else:
            continue
        findings.append({"path": str(path), "line": line, "rule_id": rule, "symbol": symbol})
    return findings


def raise_walk_error(error: OSError) -> None:
    raise error


def rust_files(paths: list[Path]) -> list[Path]:
    files = set()
    for path in paths:
        if path.is_dir():
            for directory, _, names in path.walk(on_error=raise_walk_error):
                files.update((directory / n).resolve() for n in names if n.endswith(".rs"))
        elif path.is_file() and path.suffix == ".rs":
            files.add(path.resolve())
        else:
            raise ValueError(f"expected a Rust file or directory: {path}")
    return sorted(files)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+", help="Rust files or directories to scan")
    parser.add_argument(
        "--sim-dir",
        type=Path,
        action="append",
        default=[],
        metavar="DIR",
        help="apply simulation rules to scanned files under DIR (repeatable)",
    )
    parser.add_argument(
        "--guard-symbol",
        action="append",
        default=[],
        metavar="NAME",
        help="accept this panic guard identifier in a function body (repeatable)",
    )
    parser.add_argument("--json", action="store_true", help="print structured findings")
    args = parser.parse_args()
    for name in args.guard_symbol:
        if not name.isidentifier():
            parser.error(f"expected a guard identifier: {name}")
    findings = []
    guards = {"catch_unwind", *args.guard_symbol}
    try:
        sim_dirs = [d.resolve() for d in args.sim_dir]
        for directory in sim_dirs:
            if not directory.is_dir():
                parser.error(f"expected a simulation directory: {directory}")
        for path in rust_files(args.paths):
            if not path.is_file():
                parser.error(f"expected a regular Rust file: {path}")
            try:
                findings.extend(scan(path, any(path.is_relative_to(d) for d in sim_dirs), guards))
            except ValueError as error:
                parser.error(f"{path}: {error}")
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps({"findings": findings}, indent=2))
    else:
        for f in findings:
            print(f"{f['path']}:{f['line']}: {f['rule_id']} {f['symbol']}")
    return int(bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
