#!/usr/bin/env python3
"""Copy Xcode's bundled agent guides into a local cache outside every repository.

Xcode ships Markdown guides for coding agents inside its application bundle,
under ``IDEIntelligenceChat.framework``. They are Apple's proprietary
documentation: an agent on the same Mac may read them, and no repository may
carry them. This script copies them to a cache directory in the operator's home
so a command-line agent can open them by path.

The output directory is refused, with exit status 2 and nothing written, when it
resolves inside this repository or inside any other git checkout. A cache that
sat in a working tree would be one ``git add`` away from publishing Apple's
text.

Modes: the default copies new and changed guides and removes ones Xcode no
longer ships; ``--dry-run`` prints that plan and writes nothing; ``--check``
writes nothing and exits 1 when the cache differs from the bundle.

Exit status: 0 done or current, 1 the cache is stale (``--check``) or the Xcode
bundle has no guides to read, 2 the arguments or the output path were refused.

Standard library only, and no network access.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

DEFAULT_XCODE_APP = Path("/Applications/Xcode.app")
DEFAULT_OUT = Path("~/.cache/infiquetra/xcode-agent-docs")
DOCUMENTATION_RELATIVE = Path(
    "Contents/PlugIns/IDEIntelligenceChat.framework/Versions/A/Resources/AdditionalDocumentation"
)
GUIDE_SUFFIX = ".md"
INDEX_NAME = "index.json"
INDEX_SCHEMA_VERSION = "1"
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]

EXIT_OK, EXIT_STALE, EXIT_REFUSED = 0, 1, 2


class Refused(Exception):
    """The request must not be carried out; nothing has been written."""


def enclosing_checkout(path: Path) -> Path | None:
    """The git working tree `path` sits in, or None.

    `path` need not exist yet, so the walk starts at the path itself and climbs
    its parents. A ``.git`` entry is a directory in an ordinary checkout and a
    file in a linked worktree or a submodule; either marks a working tree.
    """
    for candidate in (path, *path.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def resolve_out(raw: Path) -> Path:
    """Return the absolute output directory, or raise Refused."""
    out = raw.expanduser().resolve()
    if out == REPOSITORY_ROOT or REPOSITORY_ROOT in out.parents:
        raise Refused(
            f"--out {out} is inside this repository ({REPOSITORY_ROOT}); Apple's documentation "
            "must never be written into a checkout"
        )
    checkout = enclosing_checkout(out)
    if checkout is not None:
        raise Refused(
            f"--out {out} is inside the git checkout {checkout}; choose a directory outside "
            "every repository"
        )
    return out


def bundled_guides(xcode_app: Path) -> dict[str, Path]:
    """The guides the Xcode bundle ships, by file name. Symbolic links are not followed."""
    directory = xcode_app.expanduser() / DOCUMENTATION_RELATIVE
    if not directory.is_dir():
        return {}
    return {
        entry.name: entry
        for entry in sorted(directory.iterdir())
        if entry.suffix == GUIDE_SUFFIX and entry.is_file() and not entry.is_symlink()
    }


def previously_written(out: Path) -> set[str]:
    """Guide names an earlier run recorded, so only files this script wrote are ever removed."""
    try:
        document = json.loads((out / INDEX_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    files = document.get("files") if isinstance(document, dict) else None
    if not isinstance(files, dict):
        return set()
    return {
        name
        for name in files
        if isinstance(name, str) and name.endswith(GUIDE_SUFFIX) and Path(name).name == name
    }


def render_index(digests: dict[str, str]) -> str:
    document = {
        "schema_version": INDEX_SCHEMA_VERSION,
        "source": DOCUMENTATION_RELATIVE.as_posix(),
        "files": dict(sorted(digests.items())),
    }
    return json.dumps(document, indent=2) + "\n"


def _write(path: Path, payload: bytes) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_bytes(payload)
    os.replace(temporary, path)


def plan(guides: dict[str, Path], out: Path) -> tuple[dict[str, bytes], list[str], list[str]]:
    """Return (payload by name, names to write, stale names to remove)."""
    payloads = {name: path.read_bytes() for name, path in guides.items()}
    to_write = [
        name
        for name, payload in payloads.items()
        if not (out / name).is_file() or (out / name).read_bytes() != payload
    ]
    stale = sorted(
        name for name in previously_written(out) - set(guides) if (out / name).is_file()
    )
    return payloads, to_write, stale


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Copy the agent guides Xcode ships in its application bundle into a local cache "
            "outside every repository. The guides are Apple's documentation and are never "
            "written into a git checkout."
        ),
        epilog=(
            "Exit status: 0 done or current; 1 the cache is stale (--check) or the Xcode bundle "
            "has no guides; 2 the arguments or the output path were refused."
        ),
    )
    parser.add_argument(
        "--xcode-app",
        type=Path,
        default=DEFAULT_XCODE_APP,
        help=f"the Xcode application bundle (default: {DEFAULT_XCODE_APP})",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"the cache directory to write (default: {DEFAULT_OUT})",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run", action="store_true", help="print what would change and write nothing"
    )
    mode.add_argument(
        "--check",
        action="store_true",
        help="write nothing; exit 1 when the cache differs from the Xcode bundle",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        out = resolve_out(arguments.out)
    except Refused as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_REFUSED

    guides = bundled_guides(arguments.xcode_app)
    if not guides:
        print(
            f"error: no agent guides found under {arguments.xcode_app / DOCUMENTATION_RELATIVE}; "
            "this needs a Mac with a version of Xcode that ships them",
            file=sys.stderr,
        )
        return EXIT_STALE

    payloads, to_write, stale = plan(guides, out)
    index = render_index(
        {name: hashlib.sha256(payload).hexdigest() for name, payload in payloads.items()}
    )
    index_path = out / INDEX_NAME
    index_current = index_path.is_file() and index_path.read_text(encoding="utf-8") == index
    current = not to_write and not stale and index_current

    if arguments.check or arguments.dry_run:
        verb = "stale" if arguments.check else "would write"
        for name in to_write:
            print(f"{verb}: {name}")
        for name in stale:
            print(f"{'stale' if arguments.check else 'would remove'}: {name}")
        if not index_current:
            print(f"{verb}: {INDEX_NAME}")
        print(
            f"{out}: "
            + ("current" if current else "differs from the Xcode bundle")
            + f" ({len(guides)} guides)"
        )
        return EXIT_STALE if arguments.check and not current else EXIT_OK

    out.mkdir(parents=True, exist_ok=True)
    for name in to_write:
        _write(out / name, payloads[name])
        print(f"wrote {name}")
    for name in stale:
        (out / name).unlink()
        print(f"removed {name}")
    if not index_current:
        _write(index_path, index.encode("utf-8"))
    print(f"{out}: {len(guides)} guides current ({len(to_write)} written, {len(stale)} removed)")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
