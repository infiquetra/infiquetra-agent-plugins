# --- generated bundle stamp: do not edit ---
# generated-by: scripts/bundle_fleet_module.py
# source-version: 0.37.1
# source-commit: authored
# source-path: scripts/fleet_commons/systemone_client.py
# source-sha256: 1acf4fba0b0f28315dbd10f63e119288646f6ce1d210302040b34437a0c8e193
# output-sha256: 1acf4fba0b0f28315dbd10f63e119288646f6ce1d210302040b34437a0c8e193
# --- end generated bundle stamp ---
"""System One client for Liquid Decisions, TypeSafe and Fastino GLiDE (issues #382, #438).

One calling interface over three vendors that share the System One question
vocabulary but not its image transport:

* ``provider="liquid"`` posts to Liquid's hosted Decisions endpoint with
  ``LIQUID_API_KEY``. Images travel as Liquid's top-level ``images`` array of
  base64 data URLs, and every answer type this module parses is available.
  Liquid's data page (docs.liquid.ai/api/guides/your-data) says standard
  endpoints may save prompts and outputs, and that only endpoints identified as
  zero data retention keep nothing. It does not say whether the Decisions
  endpoint is one of them. Confirm that with Liquid before sending sensitive
  captures.
* ``provider="typesafe"`` posts to TypeSafe's System One endpoint with
  ``TYPESAFE_API_KEY``. Images travel as documented ``assets`` entries that the
  state references by name. TypeSafe turns images and ``box`` questions off by
  default and requires ``TypeSafe-Danger-Zone-Images: true`` on any request that
  carries either (docs.typesafe.ai/images). Its documentation does not state
  how long images are kept. The client refuses such a request unless the caller
  passes ``allow_typesafe_retained_images=True``, which sends the header. The
  name is the one issue #382 fixed for the parameter. Read it as "allow images
  to leave the machine for TypeSafe", not as a statement of TypeSafe's policy.
* ``provider="fastino"`` posts text to Fastino's System One endpoint with
  ``FASTINO_API_KEY`` in an ``X-API-Key`` header. The body holds only ``model``,
  ``state`` and ``questions``, because the endpoint refuses anything else. This
  client sends it no images.

Four properties this module exists to guarantee:

* **The key never leaks.** It is read at request time and placed only in the
  provider's credential header. No result, log record or exception carries it, and
  every exception message is scrubbed before it is raised.
* **A request that the vendor would refuse never leaves the machine.** Image
  formats are identified from their magic bytes, and the count, per-image size,
  aspect ratio, 32x32 patch budget, single-image rule for box questions and the
  serialized body cap are all checked before a socket opens.
  :class:`ImageBudgetExceededError` reports each image's dimensions, patch count
  and byte size, so a caller can downsample deterministically.
* **An answer the client does not understand is an error, not a guess.** Every
  answer is checked against the schema its vendor documents and its question
  type. Anything else raises :class:`SystemOneProtocolError`.
* **Standard library only.** ``tests/test_systemone_stdlib_imports.py`` enforces
  it. Redaction, truncation, the HTTPS rule and the redirect handler come from the sibling
  ``typesafe_client`` and retry comes from ``retry_backoff``, both loaded from
  this file's directory.

The vendor contracts and their sources are in
``plugins/fleet-core/references/systemone-multimodal.md``.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import math
import os
import re
import socket
import struct
import time
import urllib.error
import urllib.request
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any


def _load_sibling(name: str):
    """Load ``<this file's directory>/<name>.py``.

    Portable stand-in for ``fleet_commons_shim.load``. A module is always read
    from the directory that holds this file, so the same source works in
    ``fleet_commons/`` and in any generated ``_bundled/`` copy.
    """
    import importlib.util
    import sys
    from pathlib import Path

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
_retry_backoff = _load_sibling("retry_backoff")

# --------------------------------------------------------------------------- #
# Providers, endpoints and models
# --------------------------------------------------------------------------- #

PROVIDER_LIQUID = "liquid"
PROVIDER_TYPESAFE = "typesafe"
PROVIDER_FASTINO = "fastino"
PROVIDERS = (PROVIDER_LIQUID, PROVIDER_TYPESAFE, PROVIDER_FASTINO)
USER_AGENT = "infiquetra-systemone-client/1.0"

LIQUID_ENDPOINT = "https://api.liquid.ai/decisions/v1/systemone"
LIQUID_KEY_ENV = "LIQUID_API_KEY"
LIQUID_MODEL_ENV = "LIQUID_MODEL"
LIQUID_DEFAULT_MODEL = "d1.3-ultra"
LIQUID_FAST_MODEL = "d1.2"
LIQUID_MODELS = frozenset({LIQUID_DEFAULT_MODEL, "d1.3", "d1.2-ultra", LIQUID_FAST_MODEL})
# Names in use for this generation that the endpoint itself does not accept
# (HTTP 404 in live probes on 2026-12-22).
LIQUID_MODEL_ALIASES: Mapping[str, str] = {
    "d3.ultra": LIQUID_DEFAULT_MODEL,
    "d3-ultra": LIQUID_DEFAULT_MODEL,
    "d3": LIQUID_DEFAULT_MODEL,
}
# Deprecated model -> its documented replacement. The deprecated models answer
# only noul, choice and score and accept no images.
LIQUID_DEPRECATED_MODELS: Mapping[str, str] = {
    "d1": LIQUID_FAST_MODEL,
    "d1.1": LIQUID_FAST_MODEL,
    "d1-ultra": LIQUID_DEFAULT_MODEL,
}

TYPESAFE_KEY_ENV = _typesafe.KEY_ENV
TYPESAFE_BASE_URL_ENV = _typesafe.BASE_URL_ENV
TYPESAFE_DEFAULT_MODEL = _typesafe.DEFAULT_MODEL
TYPESAFE_IMAGES_HEADER = "TypeSafe-Danger-Zone-Images"

# From Fastino's documentation. No live request has confirmed these values.
FASTINO_ENDPOINT = "https://api.fastino.ai/v1/systemone"
FASTINO_KEY_ENV = "FASTINO_API_KEY"
FASTINO_KEY_HEADER = "X-API-Key"
FASTINO_MODEL_ENV = "FASTINO_MODEL"
FASTINO_DEFAULT_MODEL = "fastino/GLiDE"
FASTINO_SIZE_PREFIX = "fastino/GLiDE-"
FASTINO_MODEL_ALIASES: Mapping[str, str] = {
    "glide": FASTINO_DEFAULT_MODEL,
    "glide-v1.3": FASTINO_DEFAULT_MODEL,
}
FASTINO_NOUL_CRITERIA: Mapping[str, str] = {"true": "Yes", "false": "No"}

KEY_ENVS: Mapping[str, str] = {
    PROVIDER_LIQUID: LIQUID_KEY_ENV,
    PROVIDER_TYPESAFE: TYPESAFE_KEY_ENV,
    PROVIDER_FASTINO: FASTINO_KEY_ENV,
}

# Retry is per provider. Liquid documents 429, 502, 503 and 504 as retryable;
# TypeSafe documents 429 and 529. Fastino is treated like Liquid. Every other
# status is the caller's problem.
LIQUID_RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})
TYPESAFE_RETRYABLE_STATUSES = frozenset(_typesafe.RETRYABLE_STATUSES)
FASTINO_RETRYABLE_STATUSES = LIQUID_RETRYABLE_STATUSES
RETRYABLE_STATUSES: Mapping[str, frozenset[int]] = {
    PROVIDER_LIQUID: LIQUID_RETRYABLE_STATUSES,
    PROVIDER_TYPESAFE: TYPESAFE_RETRYABLE_STATUSES,
    PROVIDER_FASTINO: FASTINO_RETRYABLE_STATUSES,
}

MAX_ATTEMPTS = 3
TOTAL_DEADLINE_SECONDS = 60.0
REQUEST_TIMEOUT_SECONDS = 60.0

# --------------------------------------------------------------------------- #
# Image limits
# --------------------------------------------------------------------------- #

PATCH_SIZE = 32
TOKENS_PER_PATCH = 1.5
MAX_ASPECT_RATIO = 100

LIQUID_MAX_IMAGES = 8
LIQUID_MAX_IMAGE_BYTES = 5_000_000
# "4.5 MB" is read as decimal megabytes: the stricter reading of the two.
LIQUID_MAX_BODY_BYTES = 4_500_000
LIQUID_MAX_PATCHES = 10_000
LIQUID_MAX_QUESTIONS = 128
LIQUID_IMAGE_FORMATS = frozenset({"png", "jpeg", "webp"})

TYPESAFE_MAX_IMAGE_BYTES = 16 * 1024 * 1024
TYPESAFE_MAX_BODY_BYTES = 32 * 1024 * 1024
TYPESAFE_MIN_SIDE = 280
TYPESAFE_MAX_SIDE = 1568
TYPESAFE_IMAGE_FORMATS = frozenset({"png", "jpeg"})

CONTENT_TYPES: Mapping[str, str] = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}

# --------------------------------------------------------------------------- #
# Question types
# --------------------------------------------------------------------------- #

BOX_TYPES = frozenset({"box", "boxes"})
LIQUID_QUESTION_TYPES = frozenset({"noul", "choice", "score", "number", "spans", "box", "boxes"})
# TypeSafe documents four primitives. Boxes, number, spans and multiple choice
# are Liquid extensions and are refused rather than sent and misread.
TYPESAFE_QUESTION_TYPES = frozenset({"noul", "choice", "score", "box"})
FASTINO_QUESTION_TYPES = frozenset({"noul", "choice", "score"})
QUESTION_TYPES: Mapping[str, frozenset[str]] = {
    PROVIDER_LIQUID: LIQUID_QUESTION_TYPES,
    PROVIDER_TYPESAFE: TYPESAFE_QUESTION_TYPES,
    PROVIDER_FASTINO: FASTINO_QUESTION_TYPES,
}

_PROBABILITY_SLACK = 1e-6


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


def _scrub_text(text: str) -> str:
    return _typesafe.redact_text(text)


class SystemOneError(RuntimeError):
    """Base class. Every message is composed here and scrubbed before raising."""

    #: Requests sent before the failure. Zero means nothing left the machine.
    attempts: int = 0

    def __init__(self, message: str) -> None:
        super().__init__(_scrub_text(message))


class SystemOneConfigError(SystemOneError, ValueError):
    """Provider, model, key or endpoint configuration that cannot be used."""


class SystemOneRequestError(SystemOneError, ValueError):
    """A request the vendor would refuse, caught before a socket opens."""


class ImageInputError(SystemOneRequestError):
    """Image bytes that are not a recognizable PNG, JPEG or WebP file."""


class ImageBudgetExceededError(SystemOneRequestError):
    """The images break a documented limit. Carries the numbers to fix it."""

    def __init__(self, reasons: Sequence[str], images: Sequence[ImageInfo]) -> None:
        self.reasons = tuple(reasons)
        self.images = tuple(images)
        described = "; ".join(info.describe() for info in self.images) or "no images"
        super().__init__(f"image budget exceeded: {'; '.join(self.reasons)} [{described}]")


class SystemOneTransportError(SystemOneError):
    """The endpoint refused the request or could not be reached.

    ``status_code`` is 0 when no HTTP status was received. ``degraded`` is the
    machine-readable summary a command-line caller prints before exiting 2.
    """

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int = 0,
        attempts: int = 1,
        retry_after: float | None = None,
        vendor_error: str = "",
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.attempts = attempts
        self.retry_after = retry_after
        self.vendor_error = vendor_error

    @property
    def degraded(self) -> dict[str, Any]:
        return {
            "status": "timeout" if isinstance(self, SystemOneTimeoutError) else "error",
            "provider": self.provider,
            "http_status": self.status_code,
            "attempts": self.attempts,
            "retry_after_seconds": self.retry_after,
            "vendor_error": self.vendor_error,
            "note": str(self),
        }


class SystemOneTimeoutError(SystemOneTransportError):
    """A request or the whole retry deadline timed out."""


class SystemOneProtocolError(SystemOneError):
    """A response body this client cannot believe: bad JSON or an unknown schema.

    ``usage`` holds the integer token counts the body reported, because the
    provider did that work even though the answers are refused. It is empty when
    the body reported none.
    """

    def __init__(self, message: str, *, usage: Mapping[str, int] | None = None) -> None:
        super().__init__(message)
        self.usage: dict[str, int] = dict(usage or {})


# --------------------------------------------------------------------------- #
# Image inspection
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ImageInfo:
    """What the client knows about one image. Never the image itself."""

    index: int
    format: str
    width: int
    height: int
    byte_size: int
    sha256: str

    @property
    def content_type(self) -> str:
        return CONTENT_TYPES[self.format]

    @property
    def patches(self) -> int:
        return math.ceil(self.width / PATCH_SIZE) * math.ceil(self.height / PATCH_SIZE)

    @property
    def estimated_tokens(self) -> int:
        """Liquid rounds image tokens up per image: ``ceil(patches * 1.5)``."""
        return math.ceil(self.patches * TOKENS_PER_PATCH)

    @property
    def aspect_ratio(self) -> float:
        return max(self.width, self.height) / min(self.width, self.height)

    def describe(self) -> str:
        return (
            f"image {self.index}: {self.format} {self.width}x{self.height}, "
            f"{self.patches} patches, {self.byte_size} bytes"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "format": self.format,
            "width": self.width,
            "height": self.height,
            "byte_size": self.byte_size,
            "patches": self.patches,
            "estimated_tokens": self.estimated_tokens,
            "sha256": self.sha256,
        }


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Start-of-frame markers that carry dimensions. C4 (DHT), C8 (JPG) and CC (DAC)
# share the range but are not frames.
_JPEG_SOF_MARKERS = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)


def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[12:16] != b"IHDR":
        raise ImageInputError("PNG data is truncated before its IHDR header")
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _jpeg_size(data: bytes) -> tuple[int, int]:
    pos = 2
    length = len(data)
    while pos < length:
        if data[pos] != 0xFF:
            raise ImageInputError("JPEG data has a corrupt segment marker")
        while pos < length and data[pos] == 0xFF:
            pos += 1
        if pos >= length:
            break
        marker = data[pos]
        pos += 1
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            continue  # standalone markers carry no length
        if marker in (0xD9, 0xDA):
            break  # end of image or start of scan, before any frame header
        if pos + 2 > length:
            break
        (segment_length,) = struct.unpack(">H", data[pos : pos + 2])
        if segment_length < 2:
            raise ImageInputError("JPEG data has a corrupt segment length")
        if marker in _JPEG_SOF_MARKERS:
            if pos + 7 > length:
                break
            height, width = struct.unpack(">HH", data[pos + 3 : pos + 7])
            return width, height
        pos += segment_length
    raise ImageInputError("JPEG data has no frame header before its scan data")


def _webp_size(data: bytes) -> tuple[int, int]:
    if len(data) < 30:
        raise ImageInputError("WebP data is truncated before its frame header")
    chunk = data[12:16]
    if chunk == b"VP8 ":
        if data[23:26] != b"\x9d\x01\x2a":
            raise ImageInputError("WebP VP8 frame has no start code")
        width, height = struct.unpack("<HH", data[26:30])
        return width & 0x3FFF, height & 0x3FFF
    if chunk == b"VP8L":
        if data[20] != 0x2F:
            raise ImageInputError("WebP VP8L frame has no signature byte")
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X":
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    raise ImageInputError("WebP data has an unknown frame chunk")


def sniff_format(data: bytes) -> str:
    """Identify PNG, JPEG or WebP from magic bytes alone. Never from a filename."""
    if data.startswith(_PNG_SIGNATURE):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(data) >= 12 and data[0:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    raise ImageInputError("image is not PNG, JPEG or WebP by its leading bytes")


def inspect_image(data: bytes, index: int = 0) -> ImageInfo:
    """Read an image's format and dimensions from its header."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ImageInputError(f"image {index} must be bytes, not {type(data).__name__}")
    raw = bytes(data)
    if not raw:
        raise ImageInputError(f"image {index} is empty")
    try:
        kind = sniff_format(raw)
        if kind == "png":
            width, height = _png_size(raw)
        elif kind == "jpeg":
            width, height = _jpeg_size(raw)
        else:
            width, height = _webp_size(raw)
    except ImageInputError as exc:
        raise ImageInputError(f"image {index}: {exc}") from None
    if width <= 0 or height <= 0:
        raise ImageInputError(f"image {index}: {kind} header declares {width}x{height}")
    return ImageInfo(
        index=index,
        format=kind,
        width=width,
        height=height,
        byte_size=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
    )


@dataclass(frozen=True)
class ImageBudget:
    """The pre-flight accounting for one request."""

    provider: str
    images: tuple[ImageInfo, ...]
    serialized_bytes: int = 0

    @property
    def total_patches(self) -> int:
        return sum(info.patches for info in self.images)

    @property
    def estimated_image_tokens(self) -> int:
        return sum(info.estimated_tokens for info in self.images)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "images": [info.to_dict() for info in self.images],
            "total_patches": self.total_patches,
            "estimated_image_tokens": self.estimated_image_tokens,
            "serialized_bytes": self.serialized_bytes,
        }


def check_image_budget(
    images: Sequence[bytes],
    *,
    provider: str = PROVIDER_LIQUID,
) -> ImageBudget:
    """Inspect every image and enforce the provider's per-image and total limits.

    Collects every breach before raising, so one error names all of them.
    The serialized body cap is checked later, once the body exists.
    """
    _check_provider(provider)
    if provider == PROVIDER_FASTINO and images:
        raise SystemOneRequestError("this client sends Fastino text only, never images")
    infos = tuple(inspect_image(data, index) for index, data in enumerate(images))
    reasons: list[str] = []

    if provider == PROVIDER_LIQUID:
        if len(infos) > LIQUID_MAX_IMAGES:
            reasons.append(f"{len(infos)} images exceeds the limit of {LIQUID_MAX_IMAGES}")
        allowed, max_bytes = LIQUID_IMAGE_FORMATS, LIQUID_MAX_IMAGE_BYTES
    else:
        allowed, max_bytes = TYPESAFE_IMAGE_FORMATS, TYPESAFE_MAX_IMAGE_BYTES

    for info in infos:
        if info.format not in allowed:
            reasons.append(f"image {info.index} is {info.format}, which {provider} does not accept")
        if info.byte_size > max_bytes:
            reasons.append(
                f"image {info.index} is {info.byte_size} bytes, over the {max_bytes} byte limit"
            )
        if info.aspect_ratio > MAX_ASPECT_RATIO:
            reasons.append(
                f"image {info.index} aspect ratio {info.aspect_ratio:.1f}:1 exceeds "
                f"{MAX_ASPECT_RATIO}:1"
            )
        if provider == PROVIDER_TYPESAFE and not (
            TYPESAFE_MIN_SIDE <= info.width <= TYPESAFE_MAX_SIDE
            and TYPESAFE_MIN_SIDE <= info.height <= TYPESAFE_MAX_SIDE
        ):
            reasons.append(
                f"image {info.index} is {info.width}x{info.height}; TypeSafe needs each side "
                f"between {TYPESAFE_MIN_SIDE} and {TYPESAFE_MAX_SIDE} pixels"
            )

    budget = ImageBudget(provider=provider, images=infos)
    if provider == PROVIDER_LIQUID and budget.total_patches > LIQUID_MAX_PATCHES:
        reasons.append(
            f"{budget.total_patches} patches of {PATCH_SIZE}x{PATCH_SIZE} exceeds the limit of "
            f"{LIQUID_MAX_PATCHES} (about {budget.estimated_image_tokens} input tokens)"
        )
    if reasons:
        raise ImageBudgetExceededError(reasons, infos)
    return budget


# --------------------------------------------------------------------------- #
# Provider, model and question validation
# --------------------------------------------------------------------------- #


def _check_provider(provider: str) -> None:
    if provider not in PROVIDERS:
        raise SystemOneConfigError(
            f"unknown provider {provider!r}; expected one of {', '.join(PROVIDERS)}"
        )


def requested_model(
    provider: str,
    model: str | None = None,
    *,
    getenv: Callable[[str], str | None] | None = None,
) -> str:
    """The name to ask for: explicit argument, then the environment, then the default."""
    _check_provider(provider)
    read = getenv if getenv is not None else os.environ.get
    if provider == PROVIDER_TYPESAFE:
        return _typesafe.requested_model(model, getenv=read)
    if provider == PROVIDER_FASTINO:
        return model or read(FASTINO_MODEL_ENV) or FASTINO_DEFAULT_MODEL
    return model or read(LIQUID_MODEL_ENV) or LIQUID_DEFAULT_MODEL


def resolve_model(
    provider: str,
    model: str | None = None,
    *,
    getenv: Callable[[str], str | None] | None = None,
) -> str:
    """The model name to put on the wire, refusing deprecated and unknown models.

    An alias resolves to one pinned name. An unknown name is an error, never a
    silent substitution of an older model.
    """
    chosen = requested_model(provider, model, getenv=getenv)
    if provider == PROVIDER_TYPESAFE:
        try:
            return _typesafe.resolve_model(chosen, getenv=getenv)
        except _typesafe.TypeSafeClientError as exc:
            raise SystemOneConfigError(str(exc)) from None
    if provider == PROVIDER_FASTINO:
        chosen = FASTINO_MODEL_ALIASES.get(chosen, chosen)
        if chosen != FASTINO_DEFAULT_MODEL and not (
            chosen.startswith(FASTINO_SIZE_PREFIX) and len(chosen) > len(FASTINO_SIZE_PREFIX)
        ):
            raise SystemOneConfigError(
                f"unknown Fastino model {chosen!r}; expected {FASTINO_DEFAULT_MODEL!r} or a "
                f"size variant starting {FASTINO_SIZE_PREFIX!r}"
            )
        return chosen
    chosen = LIQUID_MODEL_ALIASES.get(chosen, chosen)
    if chosen in LIQUID_DEPRECATED_MODELS:
        raise SystemOneConfigError(
            f"Liquid model {chosen!r} is deprecated and accepts no images or typed answers; "
            f"use {LIQUID_DEPRECATED_MODELS[chosen]!r}"
        )
    if chosen not in LIQUID_MODELS:
        raise SystemOneConfigError(
            f"unknown Liquid model {chosen!r}; expected one of {', '.join(sorted(LIQUID_MODELS))}"
        )
    return chosen


def validate_questions(
    questions: Mapping[str, Any],
    *,
    provider: str,
    image_count: int,
) -> None:
    """Check question shapes and the single-image rule for box questions."""
    if not isinstance(questions, Mapping) or not questions:
        raise SystemOneRequestError("questions must be a non-empty mapping")
    allowed = QUESTION_TYPES[provider]
    if provider == PROVIDER_LIQUID and len(questions) > LIQUID_MAX_QUESTIONS:
        raise SystemOneRequestError(
            f"{len(questions)} questions exceeds the limit of {LIQUID_MAX_QUESTIONS}"
        )
    has_box = False
    for key, question in questions.items():
        if not isinstance(key, str) or not key:
            raise SystemOneRequestError("every question needs a non-empty string key")
        if not isinstance(question, Mapping):
            raise SystemOneRequestError(f"question {key!r} must be a mapping")
        kind = question.get("type")
        if kind not in allowed:
            raise SystemOneRequestError(
                f"question {key!r} has type {kind!r}, which this client does not send to "
                f"{provider}; expected one of {', '.join(sorted(allowed))}"
            )
        instructions = question.get("instructions")
        if isinstance(instructions, Mapping):
            # The verb registry's form: a question with its policy text beside it.
            policy = instructions.get("policy", "")
            if set(instructions) - {"question", "policy"} or not isinstance(policy, str):
                raise SystemOneRequestError(
                    f"question {key!r}: mapped instructions hold only 'question' and 'policy' text"
                )
            instructions = instructions.get("question")
        if not isinstance(instructions, str) or not instructions.strip():
            raise SystemOneRequestError(f"question {key!r} needs non-empty instructions")
        multiple = question.get("multiple", False)
        if not isinstance(multiple, bool):
            raise SystemOneRequestError(f"question {key!r} has a non-boolean 'multiple'")
        if multiple and (kind != "choice" or provider != PROVIDER_LIQUID):
            raise SystemOneRequestError(
                f"question {key!r}: 'multiple' is a Liquid choice option only"
            )
        if kind in BOX_TYPES:
            has_box = True
    if has_box and image_count != 1:
        raise SystemOneRequestError(
            f"a request with a box or boxes question must carry exactly 1 image, not {image_count}"
        )


# --------------------------------------------------------------------------- #
# Request building
# --------------------------------------------------------------------------- #


def _wire_questions(provider: str, questions: Mapping[str, Any]) -> dict[str, Any]:
    """The questions in the form ``provider`` accepts. The caller's mapping is not edited.

    TypeSafe takes a question and its policy as a mapping. Fastino and Liquid
    take one string. Fastino also needs explicit criteria on a yes/no question.
    """
    wired: dict[str, Any] = {}
    for key, question in questions.items():
        item = dict(question)
        if provider != PROVIDER_TYPESAFE and isinstance(item.get("instructions"), Mapping):
            parts = item["instructions"]
            text = parts["question"]
            if parts.get("policy"):
                text = f"{text}\n\nPolicy:\n{parts['policy']}"
            item["instructions"] = text
        if provider == PROVIDER_FASTINO and item.get("type") == "noul":
            if not item.get("criteria"):
                item["criteria"] = dict(FASTINO_NOUL_CRITERIA)
        wired[key] = item
    return wired


def _typesafe_reference(info: ImageInfo) -> str:
    # References are matched as plain text inside the state, so they must not
    # occur by accident. A digest prefix plus the position is unique per request.
    return f"image-{info.sha256[:16]}-{info.index}"


def _typesafe_endpoint(getenv: Callable[[str], str | None]) -> str:
    try:
        base = _typesafe._base_url(getenv)
    except _typesafe.TypeSafeClientError as exc:
        raise SystemOneConfigError(str(exc)) from None
    return f"{base}{_typesafe.SYSTEM_ONE_PATH}"


@dataclass(frozen=True)
class PreparedSystemOneRequest:
    """A request that passed every pre-flight check. Safe to print: no key."""

    provider: str
    url: str
    model: str
    body: dict[str, Any] = field(repr=False)
    headers: dict[str, str]
    budget: ImageBudget
    payload: bytes = field(repr=False)
    #: The name the caller asked for, before an alias was resolved to ``model``.
    requested_model: str = ""
    #: What ``prepare_state`` returned. Its private token is what lets the body be sent.
    prepared: Any = field(repr=False, default=None)

    @property
    def truncation(self) -> tuple[str, ...]:
        return tuple(getattr(self.prepared, "truncation", ()))


def build_request(
    state: Any,
    questions: Mapping[str, Any],
    *,
    provider: str = PROVIDER_LIQUID,
    images: Sequence[bytes] = (),
    model: str | None = None,
    allow_typesafe_retained_images: bool = False,
    getenv: Callable[[str], str | None] | None = None,
) -> PreparedSystemOneRequest:
    """Run every pre-flight check and build the body. Opens no socket.

    State and questions go through ``typesafe_client.prepare_state`` before the
    images are attached, so the redactor never sees, and never mangles, base64
    image data.
    """
    read = getenv if getenv is not None else os.environ.get
    _check_provider(provider)
    asked_model = requested_model(provider, model, getenv=read)
    chosen_model = resolve_model(provider, asked_model, getenv=read)
    images = list(images)
    validate_questions(questions, provider=provider, image_count=len(images))

    if provider == PROVIDER_TYPESAFE:
        asks_box = any(q.get("type") in BOX_TYPES for q in questions.values())
        if (images or asks_box) and not allow_typesafe_retained_images:
            raise SystemOneRequestError(
                "TypeSafe images and box questions are opt-in (they need the "
                f"{TYPESAFE_IMAGES_HEADER} header); pass allow_typesafe_retained_images=True "
                "to send them"
            )

    budget = check_image_budget(images, provider=provider)
    try:
        prepared = _typesafe.prepare_state(state, _wire_questions(provider, questions))
    except _typesafe.TypeSafeClientError as exc:
        raise SystemOneRequestError(str(exc)) from None
    safe_state, safe_questions = prepared.state, prepared.questions
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}

    if provider == PROVIDER_LIQUID:
        body: dict[str, Any] = {
            "model": chosen_model,
            "state": safe_state,
            "questions": safe_questions,
        }
        if images:
            body["images"] = [
                f"data:{info.content_type};base64,{base64.b64encode(bytes(data)).decode('ascii')}"
                for info, data in zip(budget.images, images, strict=True)
            ]
        url = LIQUID_ENDPOINT
        max_body = LIQUID_MAX_BODY_BYTES
    elif provider == PROVIDER_FASTINO:
        # Exactly these three keys: the endpoint answers any other with HTTP 422.
        body = {"model": chosen_model, "state": safe_state, "questions": safe_questions}
        url = FASTINO_ENDPOINT
        # Fastino documents no body limit. The shared token budget is far below this one.
        max_body = LIQUID_MAX_BODY_BYTES
    else:
        body = {"model": chosen_model, "questions": safe_questions}
        if images:
            references = [_typesafe_reference(info) for info in budget.images]
            body["state"] = {"context": safe_state, "images": references}
            body["assets"] = {
                reference: {
                    "type": "image",
                    "format": info.format,
                    "data_base64": base64.b64encode(bytes(data)).decode("ascii"),
                }
                for reference, info, data in zip(references, budget.images, images, strict=True)
            }
        else:
            body["state"] = safe_state
        if allow_typesafe_retained_images and (images or "box" in _types_of(questions)):
            headers[TYPESAFE_IMAGES_HEADER] = "true"
        url = _typesafe_endpoint(read)
        max_body = TYPESAFE_MAX_BODY_BYTES

    payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
    budget = ImageBudget(provider=provider, images=budget.images, serialized_bytes=len(payload))
    if len(payload) > max_body:
        raise ImageBudgetExceededError(
            [f"serialized request is {len(payload)} bytes, over the {max_body} byte limit"],
            budget.images,
        )
    return PreparedSystemOneRequest(
        provider=provider,
        url=url,
        model=chosen_model,
        body=body,
        headers=headers,
        budget=budget,
        payload=payload,
        requested_model=asked_model,
        prepared=prepared,
    )


def _types_of(questions: Mapping[str, Any]) -> set[str]:
    return {str(q.get("type")) for q in questions.values() if isinstance(q, Mapping)}


# --------------------------------------------------------------------------- #
# Answers
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class NormalizedBox:
    """A box in 0..1 fractions of the image, measured from its top-left corner.

    ``found`` is Liquid's probability that the object is present. TypeSafe's box
    answer has no such field, so it is ``None`` there.
    """

    left: float
    top: float
    right: float
    bottom: float
    found: float | None
    label: str
    confidence: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "left": self.left,
            "top": self.top,
            "right": self.right,
            "bottom": self.bottom,
            "found": self.found,
            "label": self.label,
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class Span:
    text: str
    start: int
    end: int
    found: float

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "start": self.start, "end": self.end, "found": self.found}


@dataclass(frozen=True)
class Answer:
    """One parsed answer. ``value`` depends on the type:

    noul -> probability; choice -> option name, or a tuple of names when
    ``multiple``; score -> expected level, with the most likely whole level in
    ``level`` and the expected level again in ``expected_level``; number -> number or ``None``;
    spans -> tuple of :class:`Span`; box -> :class:`NormalizedBox` or ``None``;
    boxes -> tuple of :class:`NormalizedBox`.
    """

    key: str
    type: str
    value: Any
    confidence: float | None = None
    probabilities: dict[str, float] = field(default_factory=dict)
    legend: dict[str, str] = field(default_factory=dict)
    multiple: bool = False
    found: float | None = None
    count: int | None = None
    at_least: bool | None = None
    presence: tuple[float, ...] = ()
    unit: str | None = None
    text: str | None = None
    span: tuple[int, int] | None = None
    interval: tuple[float, float] | None = None
    level: int | None = None
    expected_level: float | None = None

    def to_dict(self) -> dict[str, Any]:
        value = self.value
        if isinstance(value, (NormalizedBox, Span)):
            value = value.to_dict()
        elif isinstance(value, tuple):
            value = [v.to_dict() if isinstance(v, (NormalizedBox, Span)) else v for v in value]
        return {
            "key": self.key,
            "type": self.type,
            "value": value,
            "confidence": self.confidence,
            "probabilities": dict(self.probabilities),
            "legend": dict(self.legend),
            "multiple": self.multiple,
            "found": self.found,
            "count": self.count,
            "at_least": self.at_least,
            "presence": list(self.presence),
            "unit": self.unit,
            "text": self.text,
            "span": list(self.span) if self.span is not None else None,
            "interval": list(self.interval) if self.interval is not None else None,
            "level": self.level,
            "expected_level": self.expected_level,
        }


# Vendor-controlled values (answer types, option names, unasked keys) are
# repeated in protocol errors to make them actionable. They are clipped so a
# hostile or broken response cannot turn an error message into a payload.
MAX_ECHO_CHARS = 60
MAX_ECHO_NAMES = 5


def _clip(value: Any) -> str:
    text = repr(value)
    if len(text) <= MAX_ECHO_CHARS:
        return text
    return f"{text[: MAX_ECHO_CHARS - 3]}..."


def _clip_names(names: Sequence[str]) -> str:
    shown = ", ".join(_clip(name) for name in names[:MAX_ECHO_NAMES])
    hidden = len(names) - MAX_ECHO_NAMES
    return f"{shown} and {hidden} more" if hidden > 0 else shown


def _bad(key: str, why: str) -> SystemOneProtocolError:
    return SystemOneProtocolError(f"answer {_clip(key)}: {why}")


def _number(value: Any, key: str, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _bad(key, f"{name} is not a finite number")
    return float(value)


def _fraction(value: Any, key: str, name: str) -> float:
    number = _number(value, key, name)
    if not -_PROBABILITY_SLACK <= number <= 1 + _PROBABILITY_SLACK:
        raise _bad(key, f"{name} {number} is outside 0..1")
    return min(1.0, max(0.0, number))


def _optional_fraction(answer: Mapping[str, Any], key: str, name: str) -> float | None:
    value = answer.get(name)
    return None if value is None else _fraction(value, key, name)


def _probabilities(answer: Mapping[str, Any], key: str) -> dict[str, float]:
    raw = answer.get("probabilities")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise _bad(key, "probabilities is not a mapping")
    return {
        str(name): _fraction(p, key, f"probabilities[{_clip(name)}]") for name, p in raw.items()
    }


def _integer(value: Any, key: str, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _bad(key, f"{name} is not a non-negative integer")
    return value


def _presence(answer: Mapping[str, Any], key: str) -> tuple[float, ...]:
    raw = answer.get("presence")
    if not isinstance(raw, list):
        raise _bad(key, "presence is not a list")
    return tuple(_fraction(p, key, "presence") for p in raw)


def _collection_meta(answer: Mapping[str, Any], key: str) -> tuple[int, bool, tuple[float, ...]]:
    count = _integer(answer.get("count"), key, "count")
    at_least = answer.get("at_least")
    if not isinstance(at_least, bool):
        raise _bad(key, "at_least is not a boolean")
    return count, at_least, _presence(answer, key)


_BOX_EDGES = ("top", "bottom", "left", "right")


def _normalize_box(
    raw_box: Any, *, key: str, label: str, found: float | None, confidence: float | None
) -> NormalizedBox:
    if not isinstance(raw_box, Mapping) or set(raw_box) != set(_BOX_EDGES):
        raise _bad(key, "box is not the documented {top, bottom, left, right} mapping")
    edges = {edge: _fraction(raw_box[edge], key, f"box.{edge}") for edge in _BOX_EDGES}
    if edges["left"] > edges["right"] or edges["top"] > edges["bottom"]:
        raise _bad(key, "box edges are inverted")
    return NormalizedBox(
        left=edges["left"],
        top=edges["top"],
        right=edges["right"],
        bottom=edges["bottom"],
        found=found,
        label=label,
        confidence=confidence,
    )


def _span(raw: Any, key: str, name: str) -> tuple[int, int] | None:
    if raw is None:
        return None
    if (
        not isinstance(raw, list)
        or len(raw) != 2
        or not all(isinstance(v, int) and not isinstance(v, bool) for v in raw)
        or raw[0] > raw[1]
    ):
        raise _bad(key, f"{name} is not a [start, end] pair of integers")
    return raw[0], raw[1]


def _optional_str(answer: Mapping[str, Any], key: str, name: str) -> str | None:
    value = answer.get(name)
    if value is not None and not isinstance(value, str):
        raise _bad(key, f"{name} is not a string")
    return value


def likely_level(probabilities: Mapping[str, float], expected: float) -> int:
    """The most likely whole level, or the expected level rounded when there is no spread.

    A tie goes to the higher level, which is the cautious reading of a risk scale.
    """
    levels = {int(name): p for name, p in probabilities.items() if str(name).isdecimal()}
    if levels:
        return max(levels, key=lambda level: (levels[level], level))
    return math.floor(expected + 0.5)


def _score_levels(
    raw: Mapping[str, Any], key: str, probabilities: Mapping[str, float], provider: str
) -> tuple[int, float]:
    """``(level, expected level)`` from either vendor form.

    Liquid and TypeSafe put the expected level in ``score``. Fastino puts the
    most likely whole level there and the expected level in ``expected_level``.
    """
    if provider != PROVIDER_FASTINO or "expected_level" not in raw:
        expected = _number(raw.get("score"), key, "score")
        return likely_level(probabilities, expected), expected
    expected = _number(raw["expected_level"], key, "expected_level")
    if raw.get("score") is None:
        return likely_level(probabilities, expected), expected
    score = _number(raw["score"], key, "score")
    if not score.is_integer():
        raise _bad(key, "score is not a whole level")
    return int(score), expected


def parse_answer(
    key: str, raw: Any, question: Mapping[str, Any], *, provider: str = PROVIDER_LIQUID
) -> Answer:
    """Parse one answer against the question that asked for it."""
    if not isinstance(raw, Mapping):
        raise _bad(key, "is not a mapping")
    kind = raw.get("type")
    asked = question.get("type")
    if kind != asked:
        raise _bad(key, f"has type {_clip(kind)} but the question asked for {asked!r}")

    if kind == "noul":
        return Answer(key=key, type=kind, value=_fraction(raw.get("noul"), key, "noul"))

    if kind == "choice":
        criteria = question.get("criteria")
        options = set(criteria) if isinstance(criteria, Mapping) else None
        probabilities = _probabilities(raw, key)
        if question.get("multiple", False):
            choices = raw.get("choices")
            if not isinstance(choices, list) or not all(isinstance(c, str) for c in choices):
                raise _bad(key, "choices is not a list of option names")
            if options is not None and not set(choices) <= options:
                raise _bad(key, "choices names an option the question did not offer")
            return Answer(
                key=key,
                type=kind,
                value=tuple(choices),
                multiple=True,
                probabilities=probabilities,
                confidence=_optional_fraction(raw, key, "confidence"),
            )
        choice = raw.get("choice")
        if not isinstance(choice, str):
            raise _bad(key, "choice is not an option name")
        if options is not None and choice not in options:
            raise _bad(key, f"choice {_clip(choice)} is not an option the question offered")
        return Answer(
            key=key,
            type=kind,
            value=choice,
            probabilities=probabilities,
            confidence=_optional_fraction(raw, key, "confidence"),
        )

    if kind == "score":
        legend_raw = raw.get("legend") or {}
        if not isinstance(legend_raw, Mapping) or not all(
            isinstance(v, str) for v in legend_raw.values()
        ):
            raise _bad(key, "legend is not a mapping of level to description")
        probabilities = _probabilities(raw, key)
        level, expected = _score_levels(raw, key, probabilities, provider)
        return Answer(
            key=key,
            type=kind,
            value=expected,
            level=level,
            expected_level=expected,
            legend={str(k): v for k, v in legend_raw.items()},
            probabilities=probabilities,
            confidence=_optional_fraction(raw, key, "confidence"),
        )

    if kind == "number":
        if "number" not in raw:
            raise _bad(key, "has no number field")
        value = raw.get("number")
        interval_raw = raw.get("interval")
        interval = None
        if interval_raw is not None:
            if not isinstance(interval_raw, list) or len(interval_raw) != 2:
                raise _bad(key, "interval is not a [low, high] pair")
            interval = (
                _number(interval_raw[0], key, "interval"),
                _number(interval_raw[1], key, "interval"),
            )
        return Answer(
            key=key,
            type=kind,
            value=None if value is None else _number(value, key, "number"),
            unit=_optional_str(raw, key, "unit"),
            text=_optional_str(raw, key, "text"),
            span=_span(raw.get("span"), key, "span"),
            found=_optional_fraction(raw, key, "found"),
            interval=interval,
        )

    if kind == "spans":
        items = raw.get("spans")
        if not isinstance(items, list):
            raise _bad(key, "spans is not a list")
        spans: list[Span] = []
        for item in items:
            if not isinstance(item, Mapping) or not isinstance(item.get("text"), str):
                raise _bad(key, "a span is not the documented {text, span, found} mapping")
            pair = _span(item.get("span"), key, "span")
            if pair is None:
                raise _bad(key, "a span has no position")
            spans.append(
                Span(
                    text=item["text"],
                    start=pair[0],
                    end=pair[1],
                    found=_fraction(item.get("found"), key, "found"),
                )
            )
        count, at_least, presence = _collection_meta(raw, key)
        return Answer(
            key=key,
            type=kind,
            value=tuple(spans),
            count=count,
            at_least=at_least,
            presence=presence,
        )

    if kind == "box":
        if "box" not in raw:
            raise _bad(key, "has no box field")
        found = _optional_fraction(raw, key, "found")
        confidence = _optional_fraction(raw, key, "confidence")
        raw_box = raw.get("box")
        if raw_box is None:
            # TypeSafe can report absence with the null box alone.
            if (found is None and provider != PROVIDER_TYPESAFE) or (
                found is not None and found >= 0.5
            ):
                raise _bad(key, "box is null without a found probability under 0.5")
            return Answer(key=key, type=kind, value=None, found=found, confidence=confidence)
        if found is not None and found < 0.5:
            raise _bad(key, "box is present although found is under 0.5")
        box = _normalize_box(raw_box, key=key, label=key, found=found, confidence=confidence)
        return Answer(key=key, type=kind, value=box, found=found, confidence=confidence)

    if kind == "boxes":
        items = raw.get("boxes")
        if not isinstance(items, list):
            raise _bad(key, "boxes is not a list")
        boxes: list[NormalizedBox] = []
        for item in items:
            if not isinstance(item, Mapping) or "box" not in item:
                raise _bad(key, "a boxes entry is not the documented {box, found} mapping")
            boxes.append(
                _normalize_box(
                    item["box"],
                    key=key,
                    label=key,
                    found=_fraction(item.get("found"), key, "found"),
                    confidence=_optional_fraction(item, key, "confidence"),
                )
            )
        count, at_least, presence = _collection_meta(raw, key)
        return Answer(
            key=key,
            type=kind,
            value=tuple(boxes),
            count=count,
            at_least=at_least,
            presence=presence,
        )

    raise _bad(key, f"has unknown type {_clip(kind)}")


def parse_answers(
    raw: Any, questions: Mapping[str, Any], *, provider: str = PROVIDER_LIQUID
) -> dict[str, Answer]:
    """Parse every answer; an answer missing, extra or malformed is an error."""
    if not isinstance(raw, Mapping):
        raise SystemOneProtocolError("the response has no 'answers' mapping")
    missing = sorted(set(questions) - set(raw))
    extra = sorted(str(k) for k in set(raw) - set(questions))
    if missing:
        raise SystemOneProtocolError(f"the response has no answer for {_clip_names(missing)}")
    if extra:
        raise SystemOneProtocolError(f"the response answers unasked keys {_clip_names(extra)}")
    return {
        key: parse_answer(key, raw[key], question, provider=provider)
        for key, question in questions.items()
    }


# --------------------------------------------------------------------------- #
# Transport
# --------------------------------------------------------------------------- #


class _StatusError(Exception):
    def __init__(self, status: int, note: str, retry_after: str | None, vendor_error: str):
        super().__init__(note)
        self.status_code = status
        self.note = note
        self.retry_after = retry_after
        self.vendor_error = vendor_error
        self.deadline_spent = False


class _Timeout(Exception):
    pass


_VENDOR_TOKEN = re.compile(r"\A[a-z][a-z0-9_]{0,63}\Z")


def _vendor_error(exc: urllib.error.HTTPError) -> str:
    """The vendor's error type and code, if they are short machine tokens.

    The vendor's free-text message is never used: it may quote the request.
    """
    try:
        body = exc.read(65_536)
        parsed = json.loads(body)
    except Exception:  # noqa: BLE001 - no usable error body
        return ""
    error = parsed.get("error") if isinstance(parsed, dict) else None
    if not isinstance(error, dict):
        return ""
    tokens = [
        str(error.get(name))
        for name in ("type", "code")
        if isinstance(error.get(name), str) and _VENDOR_TOKEN.match(error[name])
    ]
    return "/".join(tokens)


def _send(
    prepared: PreparedSystemOneRequest,
    *,
    key: str,
    urlopen: Callable[..., Any],
    timeout: float,
) -> dict[str, Any]:
    # The last point before the bytes leave the machine, so the guard is here too.
    try:
        _typesafe._require_prepared(prepared.prepared)
    except _typesafe.TypeSafeClientError as exc:
        raise SystemOneRequestError(str(exc)) from None
    headers = dict(prepared.headers)
    if prepared.provider == PROVIDER_FASTINO:
        headers[FASTINO_KEY_HEADER] = key
    else:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(  # noqa: S310 - https enforced for every provider
        prepared.url, data=prepared.payload, method="POST", headers=headers
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        try:
            hint = exc.headers.get("Retry-After") if exc.headers is not None else None
        except Exception:  # noqa: BLE001 - an unreadable header bag is no hint
            hint = None
        raise _StatusError(
            exc.code, f"HTTP {exc.code} from {prepared.provider}", hint, _vendor_error(exc)
        ) from None
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), (socket.timeout, TimeoutError)):
            raise _Timeout("the request timed out") from None
        raise _StatusError(0, f"{prepared.provider} could not be reached", None, "") from None
    except TimeoutError:
        raise _Timeout("the request timed out") from None
    try:
        parsed = json.loads(raw)
    except Exception:  # noqa: BLE001 - any parse failure is a malformed body
        raise SystemOneProtocolError("the response body is not valid JSON") from None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("answers"), dict):
        raise SystemOneProtocolError(
            "the response body has no 'answers' mapping", usage=_token_counts(parsed)
        )
    return parsed


def _token_counts(parsed: Any) -> dict[str, int]:
    """The integer counts in a reply's ``usage``. Anything else is dropped."""
    raw = parsed.get("usage") if isinstance(parsed, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, int) and not isinstance(v, bool)}


def _resolve_key(provider: str, getenv: Callable[[str], str | None]) -> str:
    # SECRET BOUNDARY: the value is placed only in the provider's credential header.
    name = KEY_ENVS[provider]
    key = getenv(name)
    if not key:
        raise SystemOneConfigError(f"{name} is not set in the environment; no request was sent")
    return key


def _without_key(exc: SystemOneError, key: str) -> SystemOneError:
    """Belt and braces: no composed message should hold the key, but check."""
    message = str(exc)
    if key and key in message:
        exc.args = (message.replace(key, _typesafe.REDACTION_PLACEHOLDER),)
    if key and isinstance(exc, SystemOneProtocolError):
        # The vendor chose these names, so one could echo the key.
        exc.usage = {name: count for name, count in exc.usage.items() if key not in name}
    return exc


@dataclass(frozen=True)
class SystemOneResult:
    """A successful answer set. Carries no key and no image bytes."""

    provider: str
    requested_model: str
    resolved_model: str
    answers: dict[str, Answer]
    raw_answers: dict[str, Any] = field(repr=False)
    usage: dict[str, int]
    budget: ImageBudget
    latency_ms: int = 0
    attempts: int = 1
    transport: str = "http"
    # Non-empty when cache_dir was given and the answer could not be cached.
    cache_write_error: str = ""
    truncation: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "cache_write_error": self.cache_write_error,
            "provider": self.provider,
            "requested_model": self.requested_model,
            "resolved_model": self.resolved_model,
            "answers": {k: a.to_dict() for k, a in self.answers.items()},
            "raw_answers": self.raw_answers,
            "usage": dict(self.usage),
            "budget": self.budget.to_dict(),
            "latency_ms": self.latency_ms,
            "attempts": self.attempts,
            "transport": self.transport,
            "truncation": list(self.truncation),
        }


def _load_log_module() -> Any:
    return _load_sibling("visual_verdict_log")


def ask(
    state: Any,
    questions: Mapping[str, Any],
    *,
    provider: str = PROVIDER_LIQUID,
    images: Sequence[bytes] = (),
    model: str | None = None,
    allow_typesafe_retained_images: bool = False,
    urlopen: Callable[..., Any] | None = None,
    getenv: Callable[[str], str | None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
    max_attempts: int = MAX_ATTEMPTS,
    total_deadline: float = TOTAL_DEADLINE_SECONDS,
    cache_dir: Any = None,
) -> SystemOneResult:
    """Ask typed questions about ``state`` and up to eight images.

    Raises a :class:`SystemOneError` subclass on every failure. ``urlopen``,
    ``getenv``, ``clock`` and ``sleep`` are injection seams so tests touch no
    network and no real environment.
    """
    read = getenv if getenv is not None else os.environ.get
    opener = urlopen if urlopen is not None else _typesafe._default_urlopen
    prepared = build_request(
        state,
        questions,
        provider=provider,
        images=images,
        model=model,
        allow_typesafe_retained_images=allow_typesafe_retained_images,
        getenv=read,
    )
    key = _resolve_key(provider, read)

    store = _load_log_module() if cache_dir is not None else None
    cache_key = None
    if store is not None:
        cache_key = store.cache_key(
            provider=provider,
            requested_model=prepared.model,
            image_digests=[info.sha256 for info in prepared.budget.images],
            state=prepared.body.get("state"),
            questions=prepared.body["questions"],
        )
        # An entry counts only while the pin records the version that produced it.
        pinned = store.read_pins(cache_dir).get(f"{provider}:{prepared.model}")
        # Read the cache even with no pin, so an unreadable one stops the call before it is paid for.
        hit = store.cache_lookup(cache_key, directory=cache_dir)
        if hit is not None and pinned and hit.get("resolved_model") == pinned:
            return SystemOneResult(
                provider=provider,
                requested_model=prepared.requested_model,
                resolved_model=str(hit.get("resolved_model") or ""),
                answers=parse_answers(hit.get("raw_answers"), questions, provider=provider),
                raw_answers=dict(hit.get("raw_answers") or {}),
                usage=dict(hit.get("usage") or {}),
                budget=prepared.budget,
                latency_ms=0,
                attempts=0,
                transport="cache",
                truncation=prepared.truncation,
            )

    retryable = RETRYABLE_STATUSES[provider]
    started = clock()
    deadline = started + total_deadline
    attempts = 0
    last_status: _StatusError | None = None

    def _attempt() -> dict[str, Any]:
        nonlocal attempts, last_status
        remaining = deadline - clock()
        if remaining <= 0:
            # The deadline ran out during a backoff. Report the refusal that
            # caused the backoff, not a timeout with no HTTP status.
            if last_status is not None:
                last_status.deadline_spent = True
                last_status.note = f"{last_status.note}; the retry deadline elapsed during backoff"
                raise last_status
            raise _Timeout("the total retry deadline elapsed")
        attempts += 1
        try:
            return _send(prepared, key=key, urlopen=opener, timeout=min(timeout, remaining))
        except _StatusError as exc:
            last_status = exc
            raise

    def _is_retryable(exc: BaseException) -> bool:
        if not (isinstance(exc, _StatusError) and exc.status_code in retryable):
            return False
        if exc.deadline_spent:
            return False
        # A server that asks for a longer wait than the deadline has left is a
        # refusal now. Sleeping first would only turn its status into a timeout.
        hint = _retry_backoff.parse_retry_after(exc.retry_after)
        remaining = deadline - clock()
        if hint is not None and hint > remaining:
            exc.note = (
                f"{exc.note}; Retry-After of {hint:g}s exceeds the "
                f"{max(remaining, 0.0):.0f}s left of the retry deadline"
            )
            return False
        return True

    def _bounded_sleep(delay: float) -> None:
        sleep(max(0.0, min(delay, deadline - clock())))

    try:
        parsed = _retry_backoff.retry_with_backoff(
            _attempt,
            max_attempts=max_attempts,
            is_retryable=_is_retryable,
            retry_after=lambda exc: getattr(exc, "retry_after", None),
            sleep=_bounded_sleep,
        )
        # Read before the answers are judged: a refused reply was still paid for.
        usage = _token_counts(parsed)
        try:
            answers = parse_answers(parsed.get("answers"), questions, provider=provider)
        except SystemOneProtocolError as exc:
            exc.usage = usage
            raise
        except Exception as exc:  # noqa: BLE001 - such as a number too large for a float
            raise SystemOneProtocolError(
                f"the answers could not be read ({type(exc).__name__})", usage=usage
            ) from None
    except _Timeout as exc:
        raise _without_key(
            SystemOneTimeoutError(str(exc), provider=provider, attempts=attempts), key
        ) from None
    except _StatusError as exc:
        raise _without_key(
            SystemOneTransportError(
                f"{exc.note} after {attempts} attempt(s)"
                + (f" ({exc.vendor_error})" if exc.vendor_error else ""),
                provider=provider,
                status_code=exc.status_code,
                attempts=attempts,
                retry_after=_retry_backoff.parse_retry_after(exc.retry_after),
                vendor_error=exc.vendor_error,
            ),
            key,
        ) from None
    except SystemOneError as exc:
        exc.attempts = attempts
        raise _without_key(exc, key) from None
    except Exception as exc:  # noqa: BLE001 - never pass an unexamined string on
        raise SystemOneTransportError(
            f"the request failed ({type(exc).__name__})", provider=provider, attempts=attempts
        ) from None

    resolved = str(parsed.get("model") or "")
    result = SystemOneResult(
        provider=provider,
        requested_model=prepared.requested_model,
        resolved_model=resolved,
        answers=answers,
        raw_answers=dict(parsed["answers"]),
        usage=usage,
        budget=prepared.budget,
        latency_ms=int((clock() - started) * 1000),
        attempts=attempts,
        truncation=prepared.truncation,
    )

    if store is not None and cache_key is not None:
        # The answers are paid for and parsed. A cache that cannot be written,
        # or that refuses the record, must not throw them away: the failure is
        # recorded on the result and raised as a warning instead.
        try:
            store.reconcile_resolved_model(provider, prepared.model, resolved, directory=cache_dir)
            store.cache_store(
                cache_key,
                {"raw_answers": result.raw_answers, "usage": result.usage},
                resolved_model=resolved,
                directory=cache_dir,
            )
        except (store.VisualLogError, OSError) as exc:
            note = _scrub_text(f"the answer cache was not written ({type(exc).__name__}: {exc})")
            if key in note:
                note = note.replace(key, _typesafe.REDACTION_PLACEHOLDER)
            warnings.warn(note, RuntimeWarning, stacklevel=2)
            result = dataclasses.replace(result, cache_write_error=note)
    return result


__all__: Sequence[str] = (
    "Answer",
    "FASTINO_DEFAULT_MODEL",
    "FASTINO_ENDPOINT",
    "FASTINO_KEY_ENV",
    "ImageBudget",
    "ImageBudgetExceededError",
    "ImageInfo",
    "ImageInputError",
    "LIQUID_DEFAULT_MODEL",
    "LIQUID_ENDPOINT",
    "LIQUID_FAST_MODEL",
    "NormalizedBox",
    "PROVIDER_FASTINO",
    "PROVIDER_LIQUID",
    "PROVIDER_TYPESAFE",
    "PreparedSystemOneRequest",
    "Span",
    "SystemOneConfigError",
    "SystemOneError",
    "SystemOneProtocolError",
    "SystemOneRequestError",
    "SystemOneResult",
    "SystemOneTimeoutError",
    "SystemOneTransportError",
    "TYPESAFE_DEFAULT_MODEL",
    "TYPESAFE_IMAGES_HEADER",
    "ask",
    "build_request",
    "check_image_budget",
    "inspect_image",
    "likely_level",
    "parse_answer",
    "parse_answers",
    "requested_model",
    "resolve_model",
    "sniff_format",
    "validate_questions",
)
