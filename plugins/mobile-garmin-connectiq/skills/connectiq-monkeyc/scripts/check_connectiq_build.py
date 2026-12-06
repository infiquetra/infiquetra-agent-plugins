#!/usr/bin/env python3
"""Validate a Connect IQ manifest offline, then type-check the project when the SDK is present.

The manifest step needs nothing but the standard library, so it runs anywhere,
including a continuous integration runner that has no Connect IQ SDK. The
compiler step wraps ``monkeyc`` at its strictest type-check level and runs only
when ``monkeyc`` is on ``PATH`` and a device and developer key are known.
Without them the step is reported as skipped and the exit status is decided by
the manifest alone, unless ``--require-sdk`` says a skipped compile is a failure.

The compiler is given ``monkey.jungle`` and builds the manifest that file names.
The manifest validated here therefore has to be that same file: a jungle whose
``project.manifest`` names another manifest is an error, and so is one that
cannot be resolved to a plain path.

Exit status: 0 when every step that ran passed, 1 when a check failed or a
required step could not run, 2 when the arguments or the manifest file could not
be read at all.
"""

from __future__ import annotations

import argparse
import codecs
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from pathlib import Path

NAMESPACE = "http://www.garmin.com/xml/connectiq"
MANIFEST_NAME = "manifest.xml"
JUNGLE_NAME = "monkey.jungle"
MAX_MANIFEST_BYTES = 1024 * 1024
COMPILER = "monkeyc"
COMPILER_TIMEOUT_SECONDS = 600
STRICT_TYPECHECK_LEVEL = 3
DEVELOPER_KEY_VARIABLE = "CONNECTIQ_DEVELOPER_KEY_PATH"

#: Application types seen in Garmin's own sample manifests. A type outside this
#: list is reported as a warning, because Garmin can add one in a new SDK.
APPLICATION_TYPES = (
    "audio-content-provider-app",
    "datafield",
    "watch-app",
    "watchface",
    "widget",
)

#: Permission ids seen in Garmin's sample manifests and in public Connect IQ
#: projects. Garmin adds permissions with new API levels, so an id outside this
#: list is a warning about a likely misspelling, never an error.
KNOWN_PERMISSIONS = (
    "Ant",
    "Background",
    "BluetoothLowEnergy",
    "Communications",
    "ComplicationPublisher",
    "ComplicationSubscriber",
    "DataFieldAlert",
    "Fit",
    "FitContributor",
    "PersistedContent",
    "PersistedLocations",
    "Positioning",
    "PushNotification",
    "Sensor",
    "SensorHistory",
    "SensorLogging",
    "Steps",
    "UserProfile",
)

API_LEVEL = re.compile(r"\d+\.\d+\.\d+")
APPLICATION_ID = re.compile(
    r"[0-9A-Fa-f]{32}|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
)
PRODUCT_ID = re.compile(r"[a-z0-9][a-z0-9_]*")
PERMISSION_ID = re.compile(r"[A-Z][A-Za-z0-9]*")
ENCODING_DECLARATION = re.compile(r"""<\?xml[^>]*?encoding\s*=\s*["']([^"']+)["']""")
FORBIDDEN_DECLARATION = re.compile(r"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
#: One ``project.manifest = <path>`` line of a jungle file. The key is matched
#: in any letter case so that a line the compiler might honour is never missed.
JUNGLE_MANIFEST = re.compile(r"\s*project\.manifest\s*=\s*(.*?)\s*", re.IGNORECASE)
JUNGLE_REFERENCE = "$("

UNICODE_BOMS = (
    codecs.BOM_UTF32_BE,
    codecs.BOM_UTF32_LE,
    codecs.BOM_UTF16_BE,
    codecs.BOM_UTF16_LE,
)


class ManifestUnreadable(Exception):
    """The manifest file could not be read as bounded UTF-8 text."""


def _tag(name: str) -> str:
    return f"{{{NAMESPACE}}}{name}"


def read_manifest_text(path: Path) -> str:
    """Return the manifest as text, refusing anything but bounded UTF-8.

    The declaration scan below reads text. A UTF-16 or UTF-32 document would
    spell ``<!ENTITY`` in bytes that scan never matches, so those encodings are
    refused here instead of being handed to the parser.
    """
    try:
        size = path.stat().st_size
        if size > MAX_MANIFEST_BYTES:
            raise ManifestUnreadable(
                f"{path}: {size} bytes is larger than the {MAX_MANIFEST_BYTES} byte limit"
            )
        payload = path.read_bytes()
    except OSError as error:
        raise ManifestUnreadable(f"{path}: {error.strerror or error}") from error
    if payload.startswith(UNICODE_BOMS) or b"\x00" in payload:
        raise ManifestUnreadable(f"{path}: only UTF-8 manifests are accepted")
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ManifestUnreadable(f"{path}: not valid UTF-8 ({error.reason})") from error
    declared = ENCODING_DECLARATION.search(text[:200])
    if declared is not None and declared.group(1).lower() not in {"utf-8", "utf8", "us-ascii"}:
        raise ManifestUnreadable(
            f"{path}: declares encoding {declared.group(1)!r}; only UTF-8 manifests are accepted"
        )
    return text


def _display(tag: object) -> str:
    """An element tag as a reader would write it: iq:name inside the namespace."""
    if not isinstance(tag, str):
        return "a comment or processing instruction"
    prefix = f"{{{NAMESPACE}}}"
    if tag.startswith(prefix):
        return f"iq:{tag[len(prefix):]}"
    return f"{tag.rsplit('}', 1)[-1]} (outside the Connect IQ namespace)"


def _listed_ids(
    application: ElementTree.Element, container: str, item: str, errors: list[str]
) -> list[str]:
    """The id of every iq:<item> directly inside iq:<container>.

    Only the exact element counts. A child spelled another way, or left out of
    the Connect IQ namespace, is an error and contributes no id: the SDK reads
    iq:product and iq:uses-permission, so a misnamed entry is one the build
    silently ignores.
    """
    found: list[str] = []
    for parent in application.iterfind(_tag(container)):
        for child in parent:
            if child.tag == _tag(item):
                found.append(child.get("id") or "")
            else:
                errors.append(
                    f"iq:{container} contains {_display(child.tag)}; only iq:{item} "
                    "elements belong there"
                )
    return found


def _unique(values: list[str], what: str, errors: list[str]) -> None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            errors.append(f"{what} {value!r} is listed more than once")
        seen.add(value)


def _check_application(
    application: ElementTree.Element, errors: list[str], warnings: list[str]
) -> dict[str, object]:
    summary: dict[str, object] = {}
    for attribute in ("id", "type", "name", "entry"):
        if not (application.get(attribute) or "").strip():
            errors.append(f"iq:application is missing the {attribute} attribute")
    identifier = application.get("id") or ""
    if identifier and APPLICATION_ID.fullmatch(identifier) is None:
        errors.append(
            f"iq:application id {identifier!r} is not a UUID (32 hexadecimal digits, "
            "with or without hyphens)"
        )
    kind = application.get("type") or ""
    if kind and kind not in APPLICATION_TYPES:
        warnings.append(
            f"iq:application type {kind!r} is not one of {', '.join(APPLICATION_TYPES)}"
        )
    summary["id"], summary["type"] = identifier, kind

    current, legacy = application.get("minApiLevel"), application.get("minSdkVersion")
    if current is not None and legacy is not None:
        errors.append("iq:application states both minApiLevel and minSdkVersion; keep minApiLevel")
    level = current if current is not None else legacy
    if level is None:
        errors.append("iq:application is missing the minApiLevel attribute")
    elif API_LEVEL.fullmatch(level) is None:
        name = "minApiLevel" if current is not None else "minSdkVersion"
        errors.append(
            f"iq:application {name} {level!r} is not a three-part API level such as 3.2.0"
        )
    elif current is None:
        warnings.append(
            "iq:application uses the older attribute name minSdkVersion; current SDK "
            "manifests state minApiLevel"
        )
    summary["min_api_level"] = level

    if application.find(_tag("devices")) is not None:
        errors.append("iq:devices is not a manifest element; list target devices in iq:products")
    products = _listed_ids(application, "products", "product", errors)
    if not products:
        errors.append("iq:products lists no iq:product; name at least one target device")
    for product in products:
        if PRODUCT_ID.fullmatch(product) is None:
            errors.append(
                f"iq:product id {product!r} is not a device id (lowercase letters, digits and "
                "underscores, such as fenix7 or edge_1000)"
            )
    _unique(products, "iq:product id", errors)
    summary["products"] = products

    permissions = _listed_ids(application, "permissions", "uses-permission", errors)
    for permission in permissions:
        if PERMISSION_ID.fullmatch(permission) is None:
            errors.append(
                f"iq:uses-permission id {permission!r} is not a permission name such as "
                "Communications"
            )
        elif permission not in KNOWN_PERMISSIONS:
            warnings.append(
                f"iq:uses-permission id {permission!r} is not a permission this checker knows; "
                "check the spelling against the SDK's manifest editor"
            )
    _unique(permissions, "iq:uses-permission id", errors)
    summary["permissions"] = permissions
    return summary


def check_manifest_text(text: str) -> tuple[list[str], list[str], dict[str, object]]:
    """Return (errors, warnings, summary) for one manifest document."""
    errors: list[str] = []
    warnings: list[str] = []
    forbidden = FORBIDDEN_DECLARATION.search(text)
    if forbidden is not None:
        # Refused before parsing: a manifest never needs a document type or an
        # entity, and both are how an XML file reaches other files or expands
        # without bound.
        errors.append(
            f"the manifest carries a <!{forbidden.group(1).upper()} declaration, which is refused "
            "without parsing"
        )
        return errors, warnings, {}
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as error:
        errors.append(f"the manifest is not well-formed XML: {error}")
        return errors, warnings, {}
    if root.tag != _tag("manifest"):
        errors.append(
            f"the root element is not iq:manifest in the namespace {NAMESPACE}"
        )
        return errors, warnings, {}
    applications = root.findall(_tag("application"))
    if len(applications) != 1:
        found = "a barrel manifest" if root.find(_tag("barrel")) is not None else str(
            len(applications)
        )
        errors.append(f"expected exactly one iq:application element, found {found}")
        return errors, warnings, {}
    return errors, warnings, _check_application(applications[0], errors, warnings)


def jungle_manifests(text: str) -> list[str]:
    """Every value a jungle file assigns to project.manifest, in file order."""
    found: list[str] = []
    for line in text.splitlines():
        match = JUNGLE_MANIFEST.fullmatch(line)
        if match is not None:
            found.append(match.group(1))
    return found


def check_jungle(
    project: Path, manifest: Path, errors: list[str], warnings: list[str]
) -> Path | None:
    """Return the project's jungle file once it is known to build the manifest checked.

    The compiler is handed the jungle file, not the manifest, and builds
    whichever manifest the jungle names. So every ``project.manifest`` line has
    to name the manifest this run validated, and a jungle with no such line has
    to sit beside it, because the manifest it then builds is ``manifest.xml`` in
    its own directory. Anything else is an error, and an error stops the compile:
    a clean result must never describe one manifest while the build uses another.
    """
    jungle = project / JUNGLE_NAME
    if not jungle.is_file():
        warnings.append(f"{JUNGLE_NAME} was not found in {project}")
        return None
    try:
        text = jungle.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        errors.append(f"{JUNGLE_NAME} could not be read: {error}")
        return None
    checked = manifest.resolve()
    declared = jungle_manifests(text)
    if not declared:
        default = (jungle.parent / MANIFEST_NAME).resolve()
        if default != checked:
            errors.append(
                f"{JUNGLE_NAME} does not state project.manifest, so it builds {default}, "
                f"not the manifest checked ({checked})"
            )
        return jungle
    for value in declared:
        if not value or JUNGLE_REFERENCE in value:
            errors.append(
                f"{JUNGLE_NAME} states project.manifest as {value!r}, which this checker "
                "cannot resolve to a file; name the manifest by a plain path"
            )
        elif (jungle.parent / value).resolve() != checked:
            errors.append(
                f"{JUNGLE_NAME} names {value} as project.manifest, not the manifest "
                f"checked ({checked})"
            )
    return jungle


def run_compiler(arguments: argparse.Namespace, jungle: Path | None, products: list[str]) -> dict:
    """Run ``monkeyc`` at the requested type-check level, or say why it did not run."""
    executable = shutil.which(COMPILER)
    if executable is None:
        return {"status": "skipped", "reason": f"{COMPILER} is not on PATH"}
    device = arguments.device or (products[0] if products else None)
    key = arguments.developer_key or os.environ.get(DEVELOPER_KEY_VARIABLE)
    missing = [
        name
        for name, value in (
            (JUNGLE_NAME, jungle),
            ("a target device (--device)", device),
            (f"a developer key (--developer-key or {DEVELOPER_KEY_VARIABLE})", key),
        )
        if not value
    ]
    if missing:
        return {"status": "skipped", "reason": "the compile needs " + " and ".join(missing)}
    with tempfile.TemporaryDirectory(prefix="connectiq-check-") as scratch:
        command = [
            executable,
            "-f", str(jungle),
            "-d", str(device),
            "-o", str(Path(scratch) / "check.prg"),
            "-y", str(key),
            "-l", str(arguments.typecheck_level),
        ]  # fmt: skip
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=COMPILER_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return {"status": "failed", "device": device, "output": str(error)}
    return {
        "status": "passed" if completed.returncode == 0 else "failed",
        "device": device,
        "typecheck_level": arguments.typecheck_level,
        "returncode": completed.returncode,
        "output": (completed.stdout + completed.stderr).strip(),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Validate a Connect IQ manifest.xml offline and, when the Connect IQ SDK is "
            "installed, compile the project with monkeyc at strict type-check level 3."
        ),
        epilog=(
            "Exit status: 0 passed, 1 a check failed or a required step could not run, "
            "2 the arguments or the manifest file could not be read."
        ),
    )
    parser.add_argument(
        "--project",
        type=Path,
        help=(
            f"the Connect IQ project directory, where {JUNGLE_NAME} is read (default: the "
            "directory of --manifest when that is given, otherwise the current directory)"
        ),
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        help=(
            f"the manifest to check (default: {MANIFEST_NAME} in the project directory); it "
            f"must be the manifest {JUNGLE_NAME} builds"
        ),
    )
    parser.add_argument(
        "--manifest-only",
        action="store_true",
        help="check the manifest and jungle file only; never start the compiler",
    )
    parser.add_argument(
        "--require-sdk",
        action="store_true",
        help="fail when the compile step cannot run, instead of reporting it as skipped",
    )
    parser.add_argument(
        "--device",
        help="the product id to compile for (default: the first iq:product in the manifest)",
    )
    parser.add_argument(
        "--developer-key",
        type=Path,
        help=f"path to the developer key monkeyc signs with (default: ${DEVELOPER_KEY_VARIABLE})",
    )
    parser.add_argument(
        "--typecheck-level",
        type=int,
        choices=range(4),
        default=STRICT_TYPECHECK_LEVEL,
        help="monkeyc -l level, 0 (off) to 3 (strict); the default is 3",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.manifest_only and arguments.require_sdk:
        parser.error("--manifest-only and --require-sdk cannot be combined")
    if arguments.project is not None:
        project = arguments.project
    else:
        project = arguments.manifest.parent if arguments.manifest is not None else Path(".")
    manifest = arguments.manifest or project / MANIFEST_NAME
    try:
        text = read_manifest_text(manifest)
    except ManifestUnreadable as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    errors, warnings, summary = check_manifest_text(text)
    jungle = check_jungle(project, manifest, errors, warnings)
    if arguments.manifest_only:
        compiler = {"status": "not-requested"}
    elif errors:
        compiler = {"status": "skipped", "reason": "the manifest or jungle file has errors"}
    else:
        compiler = run_compiler(arguments, jungle, list(summary.get("products", [])))
    if compiler["status"] == "failed":
        errors.append("monkeyc reported errors")
    elif compiler["status"] == "skipped" and arguments.require_sdk:
        errors.append(f"--require-sdk was given and the compile did not run: {compiler['reason']}")

    report = {
        "manifest": str(manifest),
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "application": summary,
        "compiler": compiler,
    }
    if arguments.json:
        print(json.dumps(report, indent=2))
    else:
        for label, messages in (("error", errors), ("warning", warnings)):
            for message in messages:
                print(f"{label}: {message}")
        if compiler.get("output"):
            print(compiler["output"])
        detail = compiler.get("reason")
        print(f"compiler: {compiler['status']}" + (f" ({detail})" if detail else ""))
        print(f"{manifest}: " + ("passed" if not errors else f"{len(errors)} error(s)"))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
