# --- generated bundle stamp: do not edit ---
# generated-by: scripts/bundle_fleet_module.py
# source-version: 0.37.0
# source-commit: authored
# source-path: scripts/fleet_commons/visual_verdict_log.py
# source-sha256: 7dc55a29f25d0417fcaa3c7471f16be9aed0283737d2baffe80e22e5b9c65509
# output-sha256: 7dc55a29f25d0417fcaa3c7471f16be9aed0283737d2baffe80e22e5b9c65509
# --- end generated bundle stamp ---
"""The visual verdict ledger and the visual answer cache (issue #382).

Every visual judgment is recorded outside any model's context so an operator
can audit what was asked, and so calibration later has real history to score.
This is the image counterpart of ``jev_log``: same append-only discipline, its
own files, and a stricter rule about what may be written.

**What a record may hold.** SHA-256 digests, dimensions, byte sizes and patch
counts of the images; the provider and model identifiers; a hash of the
questions; the structured answers; and operator rationales, redacted. It never
holds image bytes, base64 image data, a data URL or a credential. The writer
refuses a record that carries any of them instead of trusting the caller.

**Where it lives.** ``INFIQUETRA_VISUAL_VERDICT_LOG_DIR`` when set, otherwise
``~/.config/infiquetra/reviews/``. Agents run in disposable git worktrees, so a
repository-rooted ledger would vanish with the worktree.

**Truncated lines.** A process killed mid-write leaves a final line without
its newline. Readers skip it and report the count. Writers start a new line
first, so the next record is never glued onto the broken one.

**Alias pinning.** The cache is keyed on the requested model alias, because the
resolved model is known only after the response arrives. A pin file records
what each provider's alias last resolved to. When the resolution shifts, every
entry cached under that alias is dropped before the new answer is stored.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _load_sibling(name: str):
    """Load ``<this file's directory>/<name>.py`` (see ``typesafe_client``)."""
    import importlib.util
    import sys

    sibling_dir = Path(__file__).resolve().parent
    cache_key = f"_fleet_commons_{name}@{sibling_dir}"
    cached = sys.modules.get(cache_key)
    if cached is not None:
        return cached
    module_path = sibling_dir / f"{name}.py"
    if not module_path.is_file():
        raise RuntimeError(f"fleet-commons: module {name!r} not found at {module_path}")
    spec = importlib.util.spec_from_file_location(cache_key, module_path)
    if spec is None or spec.loader is None:  # pragma: no cover - importlib internal failure
        raise RuntimeError(f"fleet-commons: importlib could not load {module_path}")
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[cache_key] = loaded
    try:
        spec.loader.exec_module(loaded)
    except BaseException:
        sys.modules.pop(cache_key, None)
        raise
    return loaded


_typesafe = _load_sibling("typesafe_client")

LOG_DIR_ENV = "INFIQUETRA_VISUAL_VERDICT_LOG_DIR"
DEFAULT_LOG_DIRNAME = Path(".config") / "infiquetra" / "reviews"
VERDICT_FILENAME = "visual-verdicts.jsonl"
CACHE_FILENAME = "visual-cache.jsonl"
PIN_FILENAME = "visual-model-pins.json"

KIND_VERDICT = "visual_verdict"
KIND_OVERRIDE = "visual_override"
KIND_CACHE = "visual_cache"

IMAGE_FIELDS = ("role", "sha256", "format", "width", "height", "byte_size", "patches")
_SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
# Base64 image data is long and unbroken. 200 characters of the alphabet in a
# row is far past any identifier, digest or sentence this ledger stores.
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/]{200,}={0,2}")


class VisualLogError(RuntimeError):
    """A record that must not be written, or a ledger that cannot be written."""


def log_dir(getenv: Callable[[str], str | None] | None = None) -> Path:
    read = getenv if getenv is not None else os.environ.get
    override = read(LOG_DIR_ENV)
    if override:
        return Path(override)
    return Path.home() / DEFAULT_LOG_DIRNAME


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    """SHA-256 of the canonical JSON form, so key order never changes a hash."""
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def image_digest(data: bytes) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def _timestamp(clock: Callable[[], float]) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))


# --------------------------------------------------------------------------- #
# What may be written
# --------------------------------------------------------------------------- #


def _refuse_payloads(value: Any, path: str = "record") -> None:
    """Walk a record and refuse image bytes, base64 runs and data URLs."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise VisualLogError(f"{path} holds raw bytes; the ledger stores digests only")
    if isinstance(value, str):
        if "data:image/" in value or _BASE64_RUN.search(value):
            raise VisualLogError(f"{path} holds image data; the ledger stores digests only")
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            _refuse_payloads(item, f"{path}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _refuse_payloads(item, f"{path}[{index}]")
        return
    if value is None or isinstance(value, (bool, int, float)):
        return
    raise VisualLogError(f"{path} has type {type(value).__name__}, which is not plain JSON")


def describe_image(info: Any, *, role: str) -> dict[str, Any]:
    """The only image description the ledger accepts.

    ``info`` is a ``systemone_client.ImageInfo`` or a mapping with the same
    fields. Anything beyond the allowed fields is dropped, so image bytes cannot
    ride along on an extra key.
    """
    source = info.to_dict() if hasattr(info, "to_dict") else info
    if not isinstance(source, Mapping):
        raise VisualLogError("an image description must be an ImageInfo or a mapping")
    sha = source.get("sha256")
    if not isinstance(sha, str) or not _SHA256.match(sha):
        raise VisualLogError("an image description needs a lowercase SHA-256 hex digest")
    described: dict[str, Any] = {"role": str(role), "sha256": sha}
    for name in ("width", "height", "byte_size", "patches"):
        value = source.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise VisualLogError(f"an image description needs a non-negative integer {name}")
        described[name] = value
    fmt = source.get("format")
    if not isinstance(fmt, str) or fmt not in {"png", "jpeg", "webp"}:
        raise VisualLogError("an image description needs a format of png, jpeg or webp")
    described["format"] = fmt
    return {name: described[name] for name in IMAGE_FIELDS}


def _redacted(value: Any) -> Any:
    return _typesafe.redact(value)


# --------------------------------------------------------------------------- #
# Reading and appending
# --------------------------------------------------------------------------- #


def _append(path: Path, record: Mapping[str, Any]) -> None:
    _refuse_payloads(record)
    line = (_canonical(record) + "\n").encode("utf-8")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() > 0:
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    line = b"\n" + line  # never glue a record onto a truncated line
            handle.seek(0, os.SEEK_END)
            handle.write(line)
    except OSError as exc:
        raise VisualLogError(f"could not append to {path}: {exc}") from None


def _read_lines(path: Path) -> tuple[list[dict[str, Any]], int]:
    """Intact records and the count of unreadable lines (a truncated tail)."""
    if not path.is_file():
        return [], 0
    records: list[dict[str, Any]] = []
    skipped = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            skipped += 1
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
        else:
            skipped += 1
    return records, skipped


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


# --------------------------------------------------------------------------- #
# The ledger
# --------------------------------------------------------------------------- #


def record_visual_verdict(
    *,
    decision_id: str,
    images: Sequence[Mapping[str, Any]],
    questions: Mapping[str, Any],
    answers: Mapping[str, Any],
    provider: str,
    requested_model: str,
    resolved_model: str,
    verdict: str | None = None,
    rationale: str = "",
    label: Any = None,
    directory: Path | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Append one ``visual_verdict``. Keyed by image digests and the question hash.

    ``images`` are :func:`describe_image` results; each is re-checked here.
    ``answers`` are the structured answers (``Answer.to_dict()`` values or the
    raw answer mapping). Strings in answers, rationale and label are redacted.

    Image data is refused BEFORE redaction runs. The redactor replaces
    high-entropy runs between ``/`` characters, which chops a real base64 image
    into short pieces that the later check on the finished record cannot see.
    """
    _refuse_payloads({"answers": answers, "rationale": rationale, "label": label})
    described = [describe_image(image, role=str(image.get("role", ""))) for image in images]
    by_role = {image["role"]: image["sha256"] for image in described if image["role"]}
    record: dict[str, Any] = {
        "kind": KIND_VERDICT,
        "decision_id": str(decision_id),
        "provider": str(provider),
        "requested_model": str(requested_model),
        "resolved_model": str(resolved_model),
        "images": described,
        "image_digests": [image["sha256"] for image in described],
        "reference_sha256": by_role.get("reference"),
        "candidate_sha256": by_role.get("candidate"),
        "questions_hash": digest(dict(questions)),
        "answers": _redacted(dict(answers)),
        "verdict": verdict,
        "rationale": _typesafe.redact_text(str(rationale)),
        "label": _redacted(label),
        "at": _timestamp(clock),
    }
    record["verdict_hash"] = digest(
        {
            k: record[k]
            for k in ("decision_id", "image_digests", "questions_hash", "resolved_model", "at")
        }
    )
    _append((directory or log_dir()) / VERDICT_FILENAME, record)
    return record


def record_visual_override(
    *,
    verdict_hash: str,
    chosen: Any,
    rationale: str = "",
    directory: Path | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Append an operator's ``visual_override``, linked to its verdict by hash."""
    if not isinstance(verdict_hash, str) or not _SHA256.match(verdict_hash):
        raise VisualLogError("an override must name its verdict by its 64-character hash")
    _refuse_payloads({"chosen": chosen, "rationale": rationale})  # before redaction
    record = {
        "kind": KIND_OVERRIDE,
        "verdict_hash": verdict_hash,
        "chosen": _redacted(chosen),
        "rationale": _typesafe.redact_text(str(rationale)),
        "at": _timestamp(clock),
    }
    _append((directory or log_dir()) / VERDICT_FILENAME, record)
    return record


def read_visual_verdicts(directory: Path | None = None) -> tuple[list[dict[str, Any]], int]:
    return _read_lines((directory or log_dir()) / VERDICT_FILENAME)


# --------------------------------------------------------------------------- #
# Alias pins and the cache
# --------------------------------------------------------------------------- #


def _pin_id(provider: str, alias: str) -> str:
    return f"{provider}:{alias}"


def read_pins(directory: Path | None = None) -> dict[str, str]:
    path = (directory or log_dir()) / PIN_FILENAME
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return {str(k): str(v) for k, v in parsed.items()} if isinstance(parsed, dict) else {}


def write_pin(
    provider: str, alias: str, resolved: str, directory: Path | None = None
) -> dict[str, str]:
    base = directory or log_dir()
    pins = read_pins(base)
    pins[_pin_id(provider, alias)] = resolved
    _atomic_write(base / PIN_FILENAME, json.dumps(pins, indent=2, sort_keys=True))
    return pins


@dataclass(frozen=True)
class VisualCacheKey:
    """(provider, requested alias, image digests, state hash, questions hash)."""

    provider: str
    requested_model: str
    images_hash: str
    state_hash: str
    questions_hash: str

    def as_str(self) -> str:
        return ":".join(
            (
                self.provider,
                self.requested_model,
                self.images_hash,
                self.state_hash,
                self.questions_hash,
            )
        )


def cache_key(
    *,
    provider: str,
    requested_model: str,
    image_digests: Sequence[str],
    state: Any,
    questions: Mapping[str, Any],
) -> VisualCacheKey:
    for value in image_digests:
        if not isinstance(value, str) or not _SHA256.match(value):
            raise VisualLogError("a cache key needs SHA-256 image digests, never image data")
    return VisualCacheKey(
        provider=provider,
        requested_model=requested_model,
        images_hash=digest(list(image_digests)),
        state_hash=digest(state),
        questions_hash=digest(dict(questions)),
    )


def cache_store(
    key: VisualCacheKey,
    result: Mapping[str, Any],
    *,
    resolved_model: str,
    directory: Path | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    base = directory or log_dir()
    record = {
        "kind": KIND_CACHE,
        "key": key.as_str(),
        "provider": key.provider,
        "requested_model": key.requested_model,
        "resolved_model": resolved_model,
        "result": dict(result),
        "at": _timestamp(clock),
    }
    _append(base / CACHE_FILENAME, record)
    if resolved_model:
        write_pin(key.provider, key.requested_model, resolved_model, base)
    return record


def cache_lookup(
    key: VisualCacheKey,
    *,
    directory: Path | None = None,
    current_resolved_model: str | None = None,
) -> dict[str, Any] | None:
    """The latest cached result for ``key``, with its resolved model, or ``None``.

    When ``current_resolved_model`` differs from the alias's pin, the whole
    bucket is treated as stale.
    """
    base = directory or log_dir()
    if current_resolved_model is not None:
        pinned = read_pins(base).get(_pin_id(key.provider, key.requested_model))
        if pinned is not None and pinned != current_resolved_model:
            return None
    records, _ = _read_lines(base / CACHE_FILENAME)
    wanted = key.as_str()
    for record in reversed(records):
        if record.get("key") == wanted and isinstance(record.get("result"), dict):
            found = dict(record["result"])
            found["resolved_model"] = record.get("resolved_model", "")
            return found
    return None


def invalidate_alias(provider: str, alias: str, directory: Path | None = None) -> int:
    """Drop every cache entry for ``provider``'s ``alias``. Returns the count."""
    base = directory or log_dir()
    path = base / CACHE_FILENAME
    records, _ = _read_lines(path)
    kept = [
        r
        for r in records
        if not (r.get("provider") == provider and r.get("requested_model") == alias)
    ]
    dropped = len(records) - len(kept)
    if dropped:
        _atomic_write(path, "".join(_canonical(r) + "\n" for r in kept))
    return dropped


def reconcile_resolved_model(
    provider: str, alias: str, resolved: str, *, directory: Path | None = None
) -> int:
    """Invalidate the alias's bucket if its resolution moved. Returns entries dropped."""
    if not resolved:
        return 0
    pinned = read_pins(directory or log_dir()).get(_pin_id(provider, alias))
    if pinned is not None and pinned != resolved:
        return invalidate_alias(provider, alias, directory)
    return 0


__all__: Sequence[str] = (
    "CACHE_FILENAME",
    "KIND_OVERRIDE",
    "KIND_VERDICT",
    "LOG_DIR_ENV",
    "PIN_FILENAME",
    "VERDICT_FILENAME",
    "VisualCacheKey",
    "VisualLogError",
    "cache_key",
    "cache_lookup",
    "cache_store",
    "describe_image",
    "digest",
    "image_digest",
    "invalidate_alias",
    "log_dir",
    "read_pins",
    "read_visual_verdicts",
    "reconcile_resolved_model",
    "record_visual_override",
    "record_visual_verdict",
    "write_pin",
)
