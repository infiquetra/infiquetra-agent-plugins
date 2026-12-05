#!/usr/bin/env python3
"""Validate a throwaway exploration brief and optionally check its static imports."""

import argparse
import ast
import json
import re
import sys
from pathlib import Path

FIELDS = ("QUESTION", "CORE VERB", "TIMEBOX", "THROWAWAY", "KEEP IF", "KILL IF")
NUMBER = re.compile(r"(?<![\w.])[-+]?(?:\d+(?:\.\d+)?|\.\d+)")
WEB_EXTENSIONS = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
# Consume comments and strings first, so examples of imports inside them are ignored.
WEB_IMPORT = re.compile(
    r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`"""
    r"""|\b(?:from\s*|import\s*(?:\(\s*)?|require\s*\(\s*)"""
    r"""(?P<quote>["'])(?P<module>[^"'\n]+)(?P=quote)"""
)


def check_brief(text: str) -> list[str]:
    errors = []
    if not re.search(r"^[ \t]*(?:#{1,6}[ \t]+)?\[EXPLORATION\](?:\s|$)", text, re.M):
        errors.append("Missing [EXPLORATION] heading")
    values = {}
    for line in text.splitlines():
        key, sep, value = line.strip().removeprefix("- ").partition(":")
        if sep and key in FIELDS:
            if key in values:
                errors.append(f"Duplicate {key}")
            values[key] = value.strip()
    for key in FIELDS:
        value = values.get(key, "")
        if not value:
            errors.append(f"Missing {key}")
        elif key == "THROWAWAY" and value != "true":
            errors.append("THROWAWAY must be true")
        elif key in {"KEEP IF", "KILL IF"} and not NUMBER.search(value):
            errors.append(f"{key} needs a numeric threshold")
    return errors


def python_imports(path: Path, root: Path, source: str) -> list[str]:
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        return [f"{path}:{exc.lineno}: {exc.msg}"]
    errors = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if node.level > len(path.relative_to(root).parts):
                    errors.append(f"{path}:{node.lineno}: relative import leaves spike")
                continue
            names = [node.module]
        else:
            continue
        for name in names:
            first = name.split(".")[0]
            if first in sys.stdlib_module_names:
                continue
            if (root / first).is_dir() or (root / f"{first}.py").is_file():
                continue
            errors.append(f"{path}:{node.lineno}: forbidden import {name}")
    return errors


def raise_walk_error(exc: OSError) -> None:
    raise exc


def check_code(root: Path) -> list[str]:
    if not root.is_dir():
        raise ValueError(f"{root} is not a directory")
    root = root.resolve()
    errors = []
    for directory, dirs, files in root.walk(on_error=raise_walk_error):
        for filename in sorted(files):
            path = directory / filename
            if path.is_symlink():
                errors.append(f"{path}: symlink in spike code")
                continue
            if path.suffix == ".py":
                errors.extend(python_imports(path, root, path.read_text(encoding="utf-8")))
            elif path.suffix in WEB_EXTENSIONS:
                source = path.read_text(encoding="utf-8")
                for match in WEB_IMPORT.finditer(source):
                    spec = match["module"]
                    if spec is None:
                        continue
                    local = spec.startswith(("./", "../"))
                    if local and (directory / spec).resolve().is_relative_to(root):
                        continue
                    line = source.count("\n", 0, match.start()) + 1
                    errors.append(f"{path}:{line}: forbidden import {spec}")
        dirs.sort()
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("brief", type=Path, help="path to BRIEF.md")
    parser.add_argument("--code-dir", type=Path, help="check the spike's Python and JS/TS imports")
    parser.add_argument("--json", action="store_true", help="emit a JSON validation result")
    args = parser.parse_args()
    try:
        errors = check_brief(args.brief.read_text(encoding="utf-8"))
        if args.code_dir:
            errors.extend(check_code(args.code_dir))
    except (ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"valid": False, "errors": [str(exc)]}))
        else:
            print(exc, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"valid": not errors, "errors": errors}))
    else:
        print("\n".join(errors) if errors else "Valid exploration brief")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
