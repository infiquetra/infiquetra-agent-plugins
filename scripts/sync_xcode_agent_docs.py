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

The cache directory keeps ``index.json``, a record of every guide this script
wrote there and its SHA-256. That record is what the script owns. A file in the
output directory that has a guide's name, is not in the record, and has other
content is somebody else's file: the run is refused with exit status 2 and
nothing is written. So is an ``index.json`` this script did not write.

Exit status: 0 done or current, 1 the cache is stale (``--check``) or the Xcode
bundle has no guides to read, 2 the arguments, the output path, or a file
already in the output directory were refused.

Standard library only, and no network access.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

DEFAULT_XCODE_APP = Path("/Applications/Xcode.app")
DEFAULT_OUT = Path("~/.cache/infiquetra/xcode-agent-docs")
DOCUMENTATION_RELATIVE = Path(
    "Contents/PlugIns/IDEIntelligenceChat.framework/Versions/A/Resources/AdditionalDocumentation"
)
GUIDE_SUFFIX = ".md"
INDEX_NAME = "index.json"
INDEX_SCHEMA_VERSION = "1"
TEMPORARY_PREFIX = ".sync-"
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


def owned_guides(out: Path) -> set[str]:
    """Guide names the ownership record in `out` says this script wrote.

    No record means nothing is owned yet. A record that is present but is not
    one this script writes raises Refused: overwriting it would destroy a file
    that belongs to someone else, and trusting it would let it name files for
    this script to replace or remove.
    """
    index = out / INDEX_NAME
    if not os.path.lexists(index):
        return set()
    refusal = Refused(
        f"{index} exists and is not an ownership record this script wrote; choose an empty "
        "directory for --out, or remove the file"
    )
    if index.is_symlink() or not index.is_file():
        raise refusal
    try:
        document = json.loads(index.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise refusal from error
    if (
        not isinstance(document, dict)
        or document.get("schema_version") != INDEX_SCHEMA_VERSION
        or document.get("source") != DOCUMENTATION_RELATIVE.as_posix()
        or not isinstance(document.get("files"), dict)
    ):
        raise refusal
    names = set()
    for name, digest in document["files"].items():
        if (
            not isinstance(name, str)
            or not isinstance(digest, str)
            or not name.endswith(GUIDE_SUFFIX)
            or Path(name).name != name
        ):
            raise refusal
        names.add(name)
    return names


def render_index(digests: dict[str, str]) -> str:
    document = {
        "schema_version": INDEX_SCHEMA_VERSION,
        "source": DOCUMENTATION_RELATIVE.as_posix(),
        "files": dict(sorted(digests.items())),
    }
    return json.dumps(document, indent=2) + "\n"


def _write(path: Path, payload: bytes) -> None:
    """Replace `path` with `payload` through a temporary file nobody could have prepared.

    The temporary file is created exclusively under a random name, so a link
    planted in the cache directory cannot send the bytes somewhere else, and
    ``os.replace`` swaps the directory entry without following a link at `path`.
    """
    handle = tempfile.NamedTemporaryFile(dir=path.parent, prefix=TEMPORARY_PREFIX, delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
        # The temporary file is created owner-only; a guide is documentation.
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(temporary, 0o666 & ~umask)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def plan(
    guides: dict[str, Path], out: Path, owned: set[str]
) -> tuple[dict[str, bytes], list[str], list[str]]:
    """Return (payload by name, names to write, stale names to remove), or raise Refused.

    Only a file the ownership record names is ever replaced or removed. A file
    with a guide's name and the guide's exact bytes is left as it is and joins
    the record. Anything else standing at a guide's name stops the run before
    the first write.
    """
    payloads = {name: path.read_bytes() for name, path in guides.items()}
    to_write: list[str] = []
    collisions: list[str] = []
    for name, payload in payloads.items():
        target = out / name
        if not os.path.lexists(target):
            to_write.append(name)
        elif target.is_symlink() or not target.is_file():
            collisions.append(f"{name} (not a regular file)")
        elif target.read_bytes() == payload:
            continue
        elif name in owned:
            to_write.append(name)
        else:
            collisions.append(name)
    if collisions:
        raise Refused(
            f"{out} already holds {', '.join(collisions)}, which this script did not write; "
            "nothing was changed. Move the file, or choose another directory for --out"
        )
    stale = sorted(
        name
        for name in owned - set(guides)
        if (out / name).is_file() and not (out / name).is_symlink()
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
            "has no guides; 2 the arguments, the output path, or a file already in the output "
            "directory that this script did not write were refused."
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

    try:
        payloads, to_write, stale = plan(guides, out, owned_guides(out))
    except Refused as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_REFUSED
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
