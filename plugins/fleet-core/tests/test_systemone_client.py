"""Tests for the multimodal System One client (issue #382).

No test here touches the network. Every request goes through a fake
``urlopen`` that records what would have been sent. A test that expects a
refusal asserts the fake was never called, which is what "before a socket
opens" means in practice. The key is a recognizable sentinel so every failure
path can assert it did not leak.

Response fixtures are the vendors' published example payloads, retrieved
2026-11-29, with the URL beside each one. Where a published example shortens a
list with a literal "..." element, the element is dropped and the comment says so.
"""

from __future__ import annotations

import base64
import dataclasses
import email.message
import importlib.util
import io
import json
import struct
import sys
import urllib.error
import zlib
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = REPO_ROOT / "plugins/fleet-core/scripts/fleet_commons/systemone_client.py"

SENTINEL_KEY = "SENTINEL-systemone-do-not-leak-7c1e"  # noqa: S105 - a test fixture


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("systemone_client_under_test", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sc = _load()


# --------------------------------------------------------------------------- #
# Synthetic images: only the header bytes the client inspects are meaningful.
# --------------------------------------------------------------------------- #


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def make_png(width: int, height: int, *, padding: int = 0) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    body = _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", zlib.compress(b"\x00" * 16))
    if padding:
        body += _png_chunk(b"tEXt", b"pad\x00" + b"x" * padding)
    return b"\x89PNG\r\n\x1a\n" + body + _png_chunk(b"IEND", b"")


def make_jpeg(width: int, height: int) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = (
        b"\xff\xc0"
        + struct.pack(">HBHHB", 17, 8, height, width, 3)
        + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    )
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xda\x00\x02" + b"\x00" * 8 + b"\xff\xd9"


def make_webp_vp8l(width: int, height: int) -> bytes:
    bits = (width - 1) | ((height - 1) << 14)
    payload = b"\x2f" + bits.to_bytes(4, "little") + b"\x00" * 8
    chunk = b"VP8L" + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def make_webp_vp8(width: int, height: int) -> bytes:
    payload = b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", width, height) + b"\x00" * 6
    chunk = b"VP8 " + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def make_webp_vp8x(width: int, height: int) -> bytes:
    payload = (
        b"\x00\x00\x00\x00" + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    )
    chunk = b"VP8X" + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


# --------------------------------------------------------------------------- #
# Fake transport
# --------------------------------------------------------------------------- #


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def _http_error(code: int, *, retry_after: str | None = None, body: bytes = b"") -> Exception:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(
        "https://example.invalid", code, "error", headers, io.BytesIO(body)
    )


class FakeOpener:
    """Replays a script of responses and records every request it receives."""

    def __init__(self, *script: Any) -> None:
        self.script = list(script)
        self.requests: list[Any] = []

    def __call__(self, request: Any, timeout: float | None = None) -> Any:
        self.requests.append(request)
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, (dict, list)):
            step = json.dumps(step).encode("utf-8")
        return _FakeResponse(step)

    @property
    def calls(self) -> int:
        return len(self.requests)

    def body(self, index: int = -1) -> dict[str, Any]:
        return json.loads(self.requests[index].data)


def _env(**values: str | None):
    base: dict[str, str | None] = {"LIQUID_API_KEY": SENTINEL_KEY, "TYPESAFE_API_KEY": SENTINEL_KEY}
    base.update(values)
    return base.get


def _ask(opener: FakeOpener, questions: dict[str, Any], **kwargs: Any) -> Any:
    kwargs.setdefault("getenv", _env())
    kwargs.setdefault("sleep", lambda _s: None)
    return sc.ask(kwargs.pop("state", "A screenshot."), questions, urlopen=opener, **kwargs)


NOUL_Q = {"defect": {"type": "noul", "instructions": "Does this circuit board have a defect?"}}


def _ok(answers: dict[str, Any], model: str = "d1.2-ultra") -> dict[str, Any]:
    return {"model": model, "answers": answers, "usage": {"input_tokens": 10, "output_tokens": 0}}


# --------------------------------------------------------------------------- #
# Published response fixtures
# --------------------------------------------------------------------------- #

# https://docs.liquid.ai/lfm/models/d1 (retrieved 2026-11-29), noul response.
LIQUID_NOUL_RESPONSE = {
    "model": "d1.2",
    "answers": {"is_complaint": {"type": "noul", "noul": 0.989}},
    "usage": {"input_tokens": 54, "output_tokens": 0},
}

# https://docs.liquid.ai/lfm/models/d1 (retrieved 2026-11-29), single choice answer.
LIQUID_CHOICE_ANSWER = {
    "type": "choice",
    "choice": "billing",
    "probabilities": {
        "billing": 0.970,
        "account": 0.022,
        "returns": 0.0033,
        "technical": 0.0026,
        "shipping": 0.0021,
    },
    "confidence": 0.962,
}

# https://docs.liquid.ai/lfm/models/d1 (retrieved 2026-11-29), choice with multiple.
LIQUID_MULTIPLE_ANSWER = {
    "type": "choice",
    "choices": ["billing", "delivery"],
    "probabilities": {"billing": 0.968, "delivery": 0.969, "product": 0.0024, "account": 0.0007},
}

# https://docs.liquid.ai/lfm/models/d1 (retrieved 2026-11-29), score answer.
LIQUID_SCORE_ANSWER = {
    "type": "score",
    "score": 2.994,
    "confidence": 0.994,
    "probabilities": {"0": 0.0007, "1": 0.0006, "2": 0.0023, "3": 0.9963},
    "legend": {
        "0": "Can wait: no immediate business impact, can be addressed in normal queue",
        "1": "Should handle today: minor inconvenience or non-blocking issue",
        "2": "Time-sensitive: noticeable customer impact, needs attention within hours",
        "3": "Blocking revenue: critical system failure affecting customers or revenue",
    },
}

# https://docs.liquid.ai/lfm/models/d1 (retrieved 2026-11-29), read-a-value numbers.
LIQUID_NUMBER_READ_ANSWER = {
    "type": "number",
    "number": 1234.5,
    "unit": "EUR",
    "text": "1 234,50 EUR",
    "span": [36, 48],
    "found": 1,
}
LIQUID_NUMBER_ABSENT_ANSWER = {
    "type": "number",
    "number": None,
    "unit": None,
    "text": None,
    "span": None,
    "found": 0,
}

# https://docs.liquid.ai/lfm/models/d1 (retrieved 2026-11-29), number estimate.
LIQUID_NUMBER_ESTIMATE_ANSWER = {"type": "number", "number": 26, "interval": [23, 30], "unit": None}

# https://docs.liquid.ai/lfm/models/d1 (retrieved 2026-11-29), spans answer. The
# published presence list ends with a literal "..." element, dropped here.
LIQUID_SPANS_ANSWER = {
    "type": "spans",
    "spans": [
        {"text": "Rachel Kim", "span": [8, 18], "found": 0.997},
        {"text": "1984-02-11", "span": [24, 34], "found": 0.953},
        {"text": "415-555-0142", "span": [48, 60], "found": 0.926},
        {"text": "rkim@example.com", "span": [86, 102], "found": 0.813},
    ],
    "count": 4,
    "at_least": False,
    "presence": [0.997, 0.953, 0.926, 0.813],
}

# https://docs.liquid.ai/lfm/models/d1 (retrieved 2026-11-29), box and boxes
# answers. The published boxes list ends with a literal "..." element, dropped.
LIQUID_BOX_ANSWER = {
    "type": "box",
    "box": {"top": 0.378, "bottom": 0.522, "left": 0.212, "right": 0.296},
    "found": 0.939,
    "confidence": 0.738,
}
LIQUID_BOXES_ANSWER = {
    "type": "boxes",
    "boxes": [
        {
            "box": {"top": 0.478, "bottom": 0.521, "left": 0.046, "right": 0.078},
            "found": 1,
            "confidence": 0.567,
        },
        {
            "box": {"top": 0.519, "bottom": 0.575, "left": 0.072, "right": 0.103},
            "found": 1,
            "confidence": 0.427,
        },
    ],
    "count": 4,
    "at_least": True,
    "presence": [1, 1, 0.998, 0.997],
}

# https://docs.typesafe.ai/primitives/box (retrieved 2026-11-29). TypeSafe's box
# answer has no found field.
TYPESAFE_BOX_RESPONSE = {
    "model": "jev-1.14.0",
    "answers": {
        "mug": {
            "type": "box",
            "box": {"top": 0.25, "bottom": 0.82, "left": 0.44, "right": 0.84},
            "confidence": 0.92,
        }
    },
    "usage": {"input_tokens": 290, "output_tokens": 21},
}

# https://docs.liquid.ai/api/reference/decision-models/make-decisions (retrieved
# 2026-11-29), the 429 error body.
LIQUID_429_BODY = {
    "error": {
        "message": "Rate limit exceeded for model `$MODEL_ID`. To request a higher limit, "
        "contact us at https://www.liquid.ai/connect.",
        "type": "rate_limit_error",
        "param": None,
        "code": "rate_limit_exceeded",
    }
}


# --------------------------------------------------------------------------- #
# Provider and model resolution
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("provider", ["liquid", "typesafe"])
def test_provider_sends_explicit_user_agent(provider: str) -> None:
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.85}}))
    _ask(opener, NOUL_Q, provider=provider)
    assert opener.requests[0].get_header("User-agent") == "infiquetra-systemone-client/1.0"


def test_liquid_default_request_shape() -> None:
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.85}}))
    result = _ask(opener, NOUL_Q, images=[make_png(64, 64)])
    request = opener.requests[0]
    assert request.full_url == "https://api.liquid.ai/decisions/v1/systemone"
    assert request.get_header("Authorization") == f"Bearer {SENTINEL_KEY}"
    assert request.get_header("Typesafe-danger-zone-images") is None
    body = opener.body()
    assert body["model"] == "d1.3-ultra"
    assert body["images"][0].startswith("data:image/png;base64,")
    assert base64.b64decode(body["images"][0].split(",", 1)[1]) == make_png(64, 64)
    assert "assets" not in body
    assert result.answers["defect"].value == pytest.approx(0.85)
    assert result.provider == "liquid"


def test_liquid_fast_model() -> None:
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.1}}, model="d1.2"))
    result = _ask(opener, NOUL_Q, model=sc.LIQUID_FAST_MODEL)
    assert opener.body()["model"] == "d1.2"
    assert result.resolved_model == "d1.2"


def test_text_only_liquid_request_omits_images() -> None:
    opener = FakeOpener(LIQUID_NOUL_RESPONSE)
    questions = {"is_complaint": {"type": "noul", "instructions": "Is this a complaint?"}}
    result = _ask(opener, questions, model="d1.2")
    assert "images" not in opener.body()
    assert result.answers["is_complaint"].value == pytest.approx(0.989)
    assert result.usage == {"input_tokens": 54, "output_tokens": 0}


@pytest.mark.parametrize("deprecated", ["d1", "d1.1", "d1-ultra"])
def test_deprecated_liquid_models_are_refused(deprecated: str) -> None:
    opener = FakeOpener()
    with pytest.raises(sc.SystemOneConfigError, match="deprecated"):
        _ask(opener, NOUL_Q, model=deprecated)
    assert opener.calls == 0


def test_unknown_liquid_model_and_provider_are_refused() -> None:
    opener = FakeOpener()
    with pytest.raises(sc.SystemOneConfigError, match="unknown Liquid model"):
        _ask(opener, NOUL_Q, model="d9")
    with pytest.raises(sc.SystemOneConfigError, match="unknown provider"):
        _ask(opener, NOUL_Q, provider="openai")
    assert opener.calls == 0


def test_missing_key_sends_nothing() -> None:
    opener = FakeOpener()
    with pytest.raises(sc.SystemOneConfigError, match="LIQUID_API_KEY"):
        _ask(opener, NOUL_Q, getenv=_env(LIQUID_API_KEY=None))
    with pytest.raises(sc.SystemOneConfigError, match="TYPESAFE_API_KEY"):
        _ask(opener, NOUL_Q, provider="typesafe", getenv=_env(TYPESAFE_API_KEY=None))
    assert opener.calls == 0


def test_typesafe_text_request_uses_the_typesafe_endpoint() -> None:
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.5}}, model="jev-1.14.0"))
    _ask(opener, NOUL_Q, provider="typesafe")
    request = opener.requests[0]
    assert request.full_url == "https://api.typesafe.ai/v1/systemone"
    assert opener.body()["model"] == "jev-1.16.0"
    assert request.get_header("Typesafe-danger-zone-images") is None


def test_typesafe_base_url_override_and_https_rule() -> None:
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.5}}, model="jev-1.14.0"))
    _ask(
        opener,
        NOUL_Q,
        provider="typesafe",
        getenv=_env(TYPESAFE_BASE_URL="https://typesafe.example.invalid/"),
    )
    assert opener.requests[0].full_url == "https://typesafe.example.invalid/v1/systemone"
    with pytest.raises(sc.SystemOneConfigError, match="https"):
        _ask(
            FakeOpener(),
            NOUL_Q,
            provider="typesafe",
            getenv=_env(TYPESAFE_BASE_URL="http://typesafe.example.invalid"),
        )


# --------------------------------------------------------------------------- #
# TypeSafe image opt-in and the assets form
# --------------------------------------------------------------------------- #


def test_typesafe_images_are_refused_without_opt_in() -> None:
    opener = FakeOpener()
    with pytest.raises(sc.SystemOneRequestError, match="TypeSafe-Danger-Zone-Images"):
        _ask(opener, NOUL_Q, provider="typesafe", images=[make_png(400, 400)])
    assert opener.calls == 0


def test_typesafe_box_question_is_refused_without_opt_in_even_with_one_image() -> None:
    opener = FakeOpener()
    questions = {"mug": {"type": "box", "instructions": "the coffee mug in `images[0]`"}}
    with pytest.raises(sc.SystemOneRequestError, match="allow_typesafe_retained_images"):
        _ask(opener, questions, provider="typesafe", images=[make_png(400, 400)])
    assert opener.calls == 0


def test_typesafe_opt_in_sends_assets_and_the_header() -> None:
    opener = FakeOpener(TYPESAFE_BOX_RESPONSE)
    image = make_jpeg(800, 600)
    questions = {"mug": {"type": "box", "instructions": "the coffee mug in `images[0]`"}}
    result = _ask(
        opener,
        questions,
        provider="typesafe",
        images=[image],
        allow_typesafe_retained_images=True,
        state="A kitchen photo.",
    )
    assert opener.requests[0].get_header("Typesafe-danger-zone-images") == "true"
    body = opener.body()
    assert "images" not in body
    references = body["state"]["images"]
    assert body["state"]["context"] == "A kitchen photo."
    assert len(references) == 1
    asset = body["assets"][references[0]]
    assert asset["type"] == "image"
    assert asset["format"] == "jpeg"
    assert base64.b64decode(asset["data_base64"]) == image
    box = result.answers["mug"].value
    assert (box.left, box.top, box.right, box.bottom) == (0.44, 0.25, 0.84, 0.82)
    assert box.found is None
    assert box.confidence == pytest.approx(0.92)


def test_typesafe_refuses_webp_and_out_of_range_sides() -> None:
    opener = FakeOpener()
    with pytest.raises(sc.ImageBudgetExceededError, match="webp"):
        _ask(
            opener,
            NOUL_Q,
            provider="typesafe",
            images=[make_webp_vp8l(400, 400)],
            allow_typesafe_retained_images=True,
        )
    with pytest.raises(sc.ImageBudgetExceededError, match="between 280 and 1568"):
        _ask(
            opener,
            NOUL_Q,
            provider="typesafe",
            images=[make_png(2880, 1800)],
            allow_typesafe_retained_images=True,
        )
    assert opener.calls == 0


@pytest.mark.parametrize(
    "question",
    [
        {"type": "boxes", "instructions": "Every face."},
        {"type": "number", "instructions": "How many?"},
        {"type": "spans", "instructions": "Every name."},
        {"type": "choice", "multiple": True, "instructions": "Topics?", "criteria": {"a": "A"}},
    ],
)
def test_typesafe_refuses_types_it_does_not_document(question: dict[str, Any]) -> None:
    opener = FakeOpener()
    with pytest.raises(sc.SystemOneRequestError):
        _ask(
            opener,
            {"q": question},
            provider="typesafe",
            images=[make_png(400, 400)],
            allow_typesafe_retained_images=True,
        )
    assert opener.calls == 0


# --------------------------------------------------------------------------- #
# The pre-flight image budget
# --------------------------------------------------------------------------- #


def test_patch_and_token_arithmetic() -> None:
    assert sc.inspect_image(make_png(32, 32)).patches == 1
    assert sc.inspect_image(make_png(33, 32)).patches == 2
    info = sc.inspect_image(make_png(33, 33))
    assert info.patches == 4
    assert info.estimated_tokens == 6
    assert sc.inspect_image(make_png(1440, 900)).patches == 45 * 29
    # Tokens round up per image: 2 patches * 1.5 = 3, 1 patch * 1.5 -> 2.
    assert sc.inspect_image(make_png(32, 32)).estimated_tokens == 2


def test_formats_are_identified_by_magic_bytes() -> None:
    assert sc.inspect_image(make_png(10, 20)).format == "png"
    jpeg = sc.inspect_image(make_jpeg(640, 480))
    assert (jpeg.format, jpeg.width, jpeg.height) == ("jpeg", 640, 480)
    for factory in (make_webp_vp8, make_webp_vp8l, make_webp_vp8x):
        info = sc.inspect_image(factory(300, 200))
        assert (info.format, info.width, info.height) == ("webp", 300, 200)


@pytest.mark.parametrize(
    "data",
    [b"GIF89a" + b"\x00" * 40, b"\x89PNG\r\n\x1a\n\x00", b"", b"\xff\xd8\xff\xd9"],
)
def test_unrecognized_or_truncated_images_are_refused(data: bytes) -> None:
    opener = FakeOpener()
    with pytest.raises(sc.ImageInputError):
        _ask(opener, NOUL_Q, images=[data])
    assert opener.calls == 0


def test_more_than_eight_images_is_refused() -> None:
    opener = FakeOpener()
    with pytest.raises(sc.ImageBudgetExceededError, match="9 images"):
        _ask(opener, NOUL_Q, images=[make_png(32, 32)] * 9)
    assert opener.calls == 0


def test_eight_images_are_accepted() -> None:
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.2}}))
    result = _ask(opener, NOUL_Q, images=[make_png(32, 32)] * 8)
    assert len(opener.body()["images"]) == 8
    assert result.budget.total_patches == 8


def test_aspect_ratio_limit() -> None:
    _ask(
        FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.2}})),
        NOUL_Q,
        images=[make_png(3200, 32)],
    )
    opener = FakeOpener()
    with pytest.raises(sc.ImageBudgetExceededError, match="aspect ratio"):
        _ask(opener, NOUL_Q, images=[make_png(3232, 32)])
    assert opener.calls == 0


def test_hidpi_pair_exceeds_the_patch_budget_before_any_socket() -> None:
    opener = FakeOpener()
    with pytest.raises(sc.ImageBudgetExceededError) as caught:
        _ask(opener, NOUL_Q, images=[make_png(2880, 1800), make_png(2880, 1800)])
    assert opener.calls == 0
    error = caught.value
    assert "10260 patches" in str(error)
    assert "image 0: png 2880x1800, 5130 patches" in str(error)
    assert [info.patches for info in error.images] == [5130, 5130]


def test_serialized_body_cap() -> None:
    opener = FakeOpener()
    big = make_png(64, 64, padding=1_800_000)
    with pytest.raises(sc.ImageBudgetExceededError, match="serialized request"):
        _ask(opener, NOUL_Q, images=[big, big])
    assert opener.calls == 0


def test_per_image_byte_limit() -> None:
    opener = FakeOpener()
    with pytest.raises(sc.ImageBudgetExceededError, match="5000000 byte limit"):
        _ask(opener, NOUL_Q, images=[make_png(64, 64, padding=5_000_100)])
    assert opener.calls == 0


@pytest.mark.parametrize(
    ("provider", "kind", "error"),
    [
        ("liquid", "box", "exactly 1 image"),
        ("liquid", "boxes", "exactly 1 image"),
        ("typesafe", "box", "exactly 1 image"),
        ("typesafe", "boxes", "does not send to typesafe"),
    ],
)
@pytest.mark.parametrize("count", [0, 2])
def test_box_questions_need_exactly_one_image(
    provider: str, kind: str, error: str, count: int
) -> None:
    opener = FakeOpener()
    questions = {"faces": {"type": kind, "instructions": "Every face."}}
    with pytest.raises(sc.SystemOneRequestError, match=error):
        _ask(
            opener,
            questions,
            provider=provider,
            images=[make_png(400, 400)] * count,
            allow_typesafe_retained_images=True,
        )
    assert opener.calls == 0


def test_unsupported_question_type_is_refused() -> None:
    opener = FakeOpener()
    with pytest.raises(sc.SystemOneRequestError, match="text"):
        _ask(opener, {"payee": {"type": "text", "instructions": "Who issued it?"}})
    assert opener.calls == 0


# --------------------------------------------------------------------------- #
# Parsing every answer type
# --------------------------------------------------------------------------- #

CHOICE_Q = {
    "type": "choice",
    "instructions": "Intent?",
    "criteria": {k: k for k in ("billing", "account", "returns", "technical", "shipping")},
}
MULTI_Q = {
    "type": "choice",
    "multiple": True,
    "instructions": "Which topics does the message raise?",
    "criteria": {
        "billing": "Charges and payments",
        "delivery": "Shipping and arrival",
        "product": "Product quality",
        "account": "Login and profile",
    },
}
SCORE_Q = {"type": "score", "instructions": "Urgency?", "criteria": ["a", "b", "c", "d"]}


def test_parse_choice_single_and_multiple() -> None:
    single = sc.parse_answer("intent", LIQUID_CHOICE_ANSWER, CHOICE_Q)
    assert single.value == "billing"
    assert single.confidence == pytest.approx(0.962)
    assert single.probabilities["account"] == pytest.approx(0.022)
    multiple = sc.parse_answer("topics", LIQUID_MULTIPLE_ANSWER, MULTI_Q)
    assert multiple.multiple is True
    assert multiple.value == ("billing", "delivery")
    assert multiple.confidence is None


def test_parse_choice_rejects_an_option_not_offered() -> None:
    with pytest.raises(sc.SystemOneProtocolError, match="not an option"):
        sc.parse_answer("intent", {**LIQUID_CHOICE_ANSWER, "choice": "refunds"}, CHOICE_Q)


def test_parse_score() -> None:
    answer = sc.parse_answer("urgency", LIQUID_SCORE_ANSWER, SCORE_Q)
    assert answer.value == pytest.approx(2.994)
    assert answer.confidence == pytest.approx(0.994)
    assert answer.legend["3"].startswith("Blocking revenue")
    assert answer.probabilities["3"] == pytest.approx(0.9963)


def test_parse_number_forms() -> None:
    question = {"type": "number", "instructions": "How much is due?"}
    read = sc.parse_answer("total", LIQUID_NUMBER_READ_ANSWER, question)
    assert (read.value, read.unit, read.span, read.found) == (1234.5, "EUR", (36, 48), 1.0)
    absent = sc.parse_answer("vat", LIQUID_NUMBER_ABSENT_ANSWER, question)
    assert absent.value is None and absent.found == 0.0
    estimate = sc.parse_answer("people", LIQUID_NUMBER_ESTIMATE_ANSWER, question)
    assert estimate.value == 26.0
    assert estimate.interval == (23.0, 30.0)


def test_parse_spans() -> None:
    answer = sc.parse_answer(
        "pii", LIQUID_SPANS_ANSWER, {"type": "spans", "instructions": "Personal data."}
    )
    assert [span.text for span in answer.value] == [
        "Rachel Kim",
        "1984-02-11",
        "415-555-0142",
        "rkim@example.com",
    ]
    assert (answer.value[0].start, answer.value[0].end) == (8, 18)
    assert (answer.count, answer.at_least) == (4, False)


def test_parse_box_and_boxes_from_a_full_response() -> None:
    questions = {
        "glasses": {"type": "box", "instructions": "The person wearing round glasses."},
        "faces": {"type": "boxes", "instructions": "Every face.", "max": 4},
    }
    opener = FakeOpener(_ok({"glasses": LIQUID_BOX_ANSWER, "faces": LIQUID_BOXES_ANSWER}))
    result = _ask(opener, questions, images=[make_png(640, 480)])
    box = result.answers["glasses"].value
    assert box == sc.NormalizedBox(
        left=0.212,
        top=0.378,
        right=0.296,
        bottom=0.522,
        found=0.939,
        label="glasses",
        confidence=0.738,
    )
    faces = result.answers["faces"]
    assert [b.left for b in faces.value] == [0.046, 0.072]
    assert faces.value[1].confidence == pytest.approx(0.427)
    assert (faces.count, faces.at_least) == (4, True)
    assert faces.presence == (1.0, 1.0, 0.998, 0.997)
    assert faces.value[0].to_dict()["label"] == "faces"


def test_box_null_when_not_found() -> None:
    # The documented rule: box is null when found is under 0.5.
    answer = sc.parse_answer(
        "glasses",
        {"type": "box", "box": None, "found": 0.12, "confidence": 0.3},
        {"type": "box", "instructions": "x"},
    )
    assert answer.value is None
    assert answer.found == pytest.approx(0.12)


@pytest.mark.parametrize("found_field", [{}, {"found": None}])
def test_typesafe_null_box_without_found_parses_cleanly_while_liquid_requires_found_under_half(
    tmp_path: Path, found_field: dict[str, None],
) -> None:
    question = {"type": "box", "instructions": "Locate the mug."}
    raw = {"type": "box", "box": None, "confidence": 0.9, **found_field}
    opener = FakeOpener(_ok({"mug": raw}, model=sc.TYPESAFE_DEFAULT_MODEL))
    for transport in ("http", "cache"):
        result = _ask(
            opener,
            {"mug": question},
            provider="typesafe",
            images=[make_png(400, 400)],
            allow_typesafe_retained_images=True,
            cache_dir=tmp_path,
        )
        assert result.transport == transport
        assert result.answers["mug"] == sc.Answer(
            key="mug", type="box", value=None, found=None, confidence=0.9
        )
    assert opener.calls == 1

    with pytest.raises(sc.SystemOneProtocolError):
        sc.parse_answer("mug", raw, question, provider="liquid")
    for provider in ("typesafe", "liquid"):
        with pytest.raises(sc.SystemOneProtocolError):
            sc.parse_answer("mug", {**raw, "found": 0.5}, question, provider=provider)
        answer = sc.parse_answer("mug", {**raw, "found": 0.49}, question, provider=provider)
        assert answer.value is None and answer.found == 0.49


@pytest.mark.parametrize(
    "raw",
    [
        {"type": "box", "box": [0.1, 0.2, 0.3, 0.4], "found": 0.9},
        {"type": "box", "box": {"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.4}, "found": 0.9},
        {"type": "box", "box": {"top": 0, "bottom": 1, "left": 0, "right": 1000}, "found": 0.9},
        {"type": "box", "box": {"top": 0.5, "bottom": 0.1, "left": 0, "right": 1}, "found": 0.9},
        {"type": "box", "box": None, "found": 0.9},
        {"type": "box", "box": None},
        {"type": "box", "box": {"top": 0, "bottom": 1, "left": 0, "right": 1}, "found": 0.2},
        {"type": "box"},
    ],
)
def test_unknown_box_schemas_fail_closed(raw: dict[str, Any]) -> None:
    with pytest.raises(sc.SystemOneProtocolError):
        sc.parse_answer("glasses", raw, {"type": "box", "instructions": "x"})


def test_boxes_entry_with_unknown_schema_fails_closed() -> None:
    raw = {**LIQUID_BOXES_ANSWER, "boxes": [{"x1": 0, "y1": 0, "x2": 1, "y2": 1}]}
    with pytest.raises(sc.SystemOneProtocolError):
        sc.parse_answer("faces", raw, {"type": "boxes", "instructions": "x"})


def test_answer_set_mismatches_fail_closed() -> None:
    question = {"defect": NOUL_Q["defect"]}
    with pytest.raises(sc.SystemOneProtocolError, match="no answer"):
        sc.parse_answers({}, question)
    with pytest.raises(sc.SystemOneProtocolError, match="unasked"):
        sc.parse_answers(
            {"defect": {"type": "noul", "noul": 0.1}, "extra": {"type": "noul", "noul": 0.1}},
            question,
        )
    with pytest.raises(sc.SystemOneProtocolError, match="asked for 'noul'"):
        sc.parse_answers({"defect": {"type": "score", "score": 1}}, question)
    with pytest.raises(sc.SystemOneProtocolError, match="unknown type|asked for"):
        sc.parse_answers({"defect": {"type": "mystery"}}, question)
    with pytest.raises(sc.SystemOneProtocolError, match="outside 0..1"):
        sc.parse_answers({"defect": {"type": "noul", "noul": 1.7}}, question)


def test_malformed_bodies_are_protocol_errors() -> None:
    with pytest.raises(sc.SystemOneProtocolError, match="not valid JSON"):
        _ask(FakeOpener(b"<html>"), NOUL_Q)
    with pytest.raises(sc.SystemOneProtocolError, match="no 'answers'"):
        _ask(FakeOpener({"model": "d1.2"}), NOUL_Q)


@pytest.mark.parametrize("provider", ["liquid", "fastino"])
@pytest.mark.parametrize("answers", [
    {}, None, [], {"defect": None}, {"defect": {"type": "noul"}}, {"other": {"type": "noul"}},
    {"defect": {"type": "noul", "noul": 10**400}},  # too large to be read as a float
])
def test_a_refused_reply_keeps_its_reported_usage(provider: str, answers: Any) -> None:
    reply = {
        "answers": answers,
        "usage": {
            "input_tokens": 1000, "output_tokens": 0, "cached": True, "cost": 0.5, "tier": "x",
            SENTINEL_KEY: 7,
        },
    }
    keys = _env(FASTINO_API_KEY=SENTINEL_KEY)
    opener = FakeOpener(reply)
    with pytest.raises(sc.SystemOneProtocolError) as caught:
        _ask(opener, NOUL_Q, provider=provider, getenv=keys)
    # Integer counts only, and no name that holds the key.
    assert caught.value.usage == {"input_tokens": 1000, "output_tokens": 0}
    assert (caught.value.attempts, opener.calls) == (1, 1)
    assert SENTINEL_KEY not in f"{caught.value}{caught.value.args!r}{vars(caught.value)!r}"


@pytest.mark.parametrize("body", [
    b"<html>", [], {"answers": {}}, {"answers": {}, "usage": None}, {"answers": {}, "usage": [1]},
    {"usage": {"input_tokens": "1000"}},
])
def test_a_refused_reply_without_usage_reports_none(body: Any) -> None:
    with pytest.raises(sc.SystemOneProtocolError) as caught:
        _ask(FakeOpener(body), NOUL_Q)
    assert caught.value.usage == {}


# --------------------------------------------------------------------------- #
# Retry
# --------------------------------------------------------------------------- #


def test_liquid_429_honors_retry_after() -> None:
    slept: list[float] = []
    opener = FakeOpener(
        _http_error(429, retry_after="3", body=json.dumps(LIQUID_429_BODY).encode()),
        _ok({"defect": {"type": "noul", "noul": 0.4}}),
    )
    result = _ask(opener, NOUL_Q, sleep=slept.append)
    assert opener.calls == 2
    assert slept == [3.0]
    assert result.attempts == 2


@pytest.mark.parametrize("status", [502, 503, 504])
def test_liquid_retries_its_documented_server_statuses(status: int) -> None:
    opener = FakeOpener(_http_error(status), _ok({"defect": {"type": "noul", "noul": 0.4}}))
    _ask(opener, NOUL_Q)
    assert opener.calls == 2


def test_liquid_does_not_retry_529_or_422() -> None:
    for status in (529, 422):
        opener = FakeOpener(_http_error(status), _ok({"defect": {"type": "noul", "noul": 0.4}}))
        with pytest.raises(sc.SystemOneTransportError) as caught:
            _ask(opener, NOUL_Q)
        assert opener.calls == 1
        assert caught.value.status_code == status


def test_typesafe_retries_529_but_not_503() -> None:
    ok = _ok({"defect": {"type": "noul", "noul": 0.4}}, model="jev-1.14.0")
    opener = FakeOpener(_http_error(529), ok)
    _ask(opener, NOUL_Q, provider="typesafe")
    assert opener.calls == 2
    opener = FakeOpener(_http_error(503), ok)
    with pytest.raises(sc.SystemOneTransportError):
        _ask(opener, NOUL_Q, provider="typesafe")
    assert opener.calls == 1


def test_exhausted_retries_surface_degraded_metadata() -> None:
    body = json.dumps(LIQUID_429_BODY).encode()
    opener = FakeOpener(*[_http_error(429, retry_after="2", body=body) for _ in range(3)])
    with pytest.raises(sc.SystemOneTransportError) as caught:
        _ask(opener, NOUL_Q)
    assert opener.calls == 3
    degraded = caught.value.degraded
    assert degraded["http_status"] == 429
    assert degraded["attempts"] == 3
    assert degraded["retry_after_seconds"] == 2.0
    assert degraded["vendor_error"] == "rate_limit_error/rate_limit_exceeded"
    assert degraded["status"] == "error"
    # The vendor's free-text message is never passed on.
    assert "liquid.ai/connect" not in str(caught.value)


def test_timeouts_are_typed() -> None:
    opener = FakeOpener(urllib.error.URLError(TimeoutError("slow")))
    with pytest.raises(sc.SystemOneTimeoutError):
        _ask(opener, NOUL_Q)


# --------------------------------------------------------------------------- #
# Credential redaction
# --------------------------------------------------------------------------- #


def test_the_key_never_appears_in_any_error() -> None:
    leaky_body = json.dumps({"error": {"type": SENTINEL_KEY, "message": SENTINEL_KEY}}).encode()
    scenarios = [
        FakeOpener(_http_error(401, body=leaky_body)),
        FakeOpener(urllib.error.URLError(f"refused for {SENTINEL_KEY}")),
        FakeOpener(b"not json " + SENTINEL_KEY.encode()),
        FakeOpener(RuntimeError(SENTINEL_KEY)),
    ]
    for opener in scenarios:
        with pytest.raises(sc.SystemOneError) as caught:
            _ask(opener, NOUL_Q)
        assert SENTINEL_KEY not in str(caught.value)
        assert SENTINEL_KEY not in repr(caught.value.args)
        if isinstance(caught.value, sc.SystemOneTransportError):
            assert SENTINEL_KEY not in json.dumps(caught.value.degraded)


def test_state_and_questions_are_redacted_but_images_are_not() -> None:
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.4}}))
    image = make_png(64, 64)
    _ask(
        opener,
        NOUL_Q,
        images=[image],
        state={"note": "token=ghp_" + "a" * 36, "api_key": "inert-example-value"},
    )
    body = opener.body()
    assert "ghp_" not in json.dumps(body["state"])
    assert body["state"]["api_key"] == "[REDACTED]"
    assert base64.b64decode(body["images"][0].split(",", 1)[1]) == image


def test_prepared_request_never_holds_the_key() -> None:
    prepared = sc.build_request("s", NOUL_Q, images=[make_png(64, 64)], getenv=_env())
    assert "Authorization" not in prepared.headers
    assert SENTINEL_KEY.encode() not in prepared.payload
    assert prepared.budget.serialized_bytes == len(prepared.payload)


# --------------------------------------------------------------------------- #
# The cache
# --------------------------------------------------------------------------- #


def test_cache_hit_skips_the_network(tmp_path: Path) -> None:
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.4}}))
    first = _ask(opener, NOUL_Q, images=[make_png(64, 64)], cache_dir=tmp_path)
    second = _ask(opener, NOUL_Q, images=[make_png(64, 64)], cache_dir=tmp_path)
    assert opener.calls == 1
    assert second.transport == "cache"
    assert second.answers["defect"].value == first.answers["defect"].value
    assert second.resolved_model == "d1.2-ultra"
    stored = (tmp_path / "visual-cache.jsonl").read_text(encoding="utf-8")
    assert "base64" not in stored and SENTINEL_KEY not in stored


# --------------------------------------------------------------------------- #
# Repair round: retry deadline, clipped vendor text, cache write failures
# --------------------------------------------------------------------------- #


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, delay: float) -> None:
        self.slept.append(delay)
        self.now += delay


def test_retry_after_beyond_the_deadline_fails_now_with_its_status() -> None:
    clock = FakeClock()
    opener = FakeOpener(
        _http_error(429, retry_after="120", body=json.dumps(LIQUID_429_BODY).encode()),
        _ok({"defect": {"type": "noul", "noul": 0.4}}),
    )
    with pytest.raises(sc.SystemOneTransportError) as caught:
        _ask(opener, NOUL_Q, clock=clock, sleep=clock.sleep, total_deadline=30.0)
    assert opener.calls == 1
    assert clock.slept == []
    error = caught.value
    assert not isinstance(error, sc.SystemOneTimeoutError)
    assert error.status_code == 429
    assert error.degraded["http_status"] == 429
    assert error.retry_after == 120.0
    assert "exceeds" in str(error)


def test_backoff_never_sleeps_past_the_deadline_and_keeps_the_status() -> None:
    clock = FakeClock()
    opener = FakeOpener(_http_error(503), _ok({"defect": {"type": "noul", "noul": 0.4}}))
    with pytest.raises(sc.SystemOneTransportError) as caught:
        _ask(opener, NOUL_Q, clock=clock, sleep=clock.sleep, total_deadline=0.2)
    assert opener.calls == 1
    assert clock.slept == [pytest.approx(0.2)]
    assert caught.value.status_code == 503
    assert caught.value.degraded["status"] == "error"
    assert "deadline elapsed" in str(caught.value)


def test_retry_after_within_the_deadline_is_still_honored() -> None:
    clock = FakeClock()
    opener = FakeOpener(
        _http_error(429, retry_after="5"), _ok({"defect": {"type": "noul", "noul": 0.4}})
    )
    result = _ask(opener, NOUL_Q, clock=clock, sleep=clock.sleep, total_deadline=30.0)
    assert clock.slept == [5.0]
    assert result.attempts == 2


def test_vendor_text_in_protocol_errors_is_clipped() -> None:
    with pytest.raises(sc.SystemOneProtocolError) as caught:
        sc.parse_answers({"defect": {"type": "x" * 5000}}, NOUL_Q)
    assert len(str(caught.value)) < 200
    extra = {f"unasked_{i}_" + "k" * 500: {"type": "noul", "noul": 0.1} for i in range(40)}
    with pytest.raises(sc.SystemOneProtocolError) as caught:
        sc.parse_answers({"defect": {"type": "noul", "noul": 0.1}, **extra}, NOUL_Q)
    assert "and 35 more" in str(caught.value)
    assert len(str(caught.value)) < 500
    with pytest.raises(sc.SystemOneProtocolError) as caught:
        sc.parse_answer("intent", {**LIQUID_CHOICE_ANSWER, "choice": "z" * 5000}, CHOICE_Q)
    assert len(str(caught.value)) < 200


def test_an_unwritable_cache_keeps_the_answer_and_records_why(tmp_path: Path) -> None:
    not_a_directory = tmp_path / "cache-is-a-file"
    not_a_directory.write_text("occupied", encoding="utf-8")
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.4}}))
    with pytest.warns(RuntimeWarning, match="answer cache was not written"):
        result = _ask(opener, NOUL_Q, cache_dir=not_a_directory)
    assert result.answers["defect"].value == pytest.approx(0.4)
    assert "not written" in result.cache_write_error
    assert result.to_dict()["cache_write_error"] == result.cache_write_error
    assert SENTINEL_KEY not in result.cache_write_error


def test_a_cache_record_the_ledger_refuses_keeps_the_answer(tmp_path: Path) -> None:
    # A vendor answer that echoes a long base64 run is refused by the cache
    # writer. The answer still reaches the caller.
    long_text = base64.b64encode(make_png(64, 64, padding=600)).decode()
    questions = {"pii": {"type": "spans", "instructions": "Every value."}}
    answer = {
        "type": "spans",
        "spans": [{"text": long_text, "span": [0, len(long_text)], "found": 0.9}],
        "count": 1,
        "at_least": False,
        "presence": [0.9],
    }
    opener = FakeOpener(_ok({"pii": answer}))
    with pytest.warns(RuntimeWarning):
        result = _ask(opener, questions, cache_dir=tmp_path)
    assert result.answers["pii"].value[0].text == long_text
    assert "VisualLogError" in result.cache_write_error
    assert not (tmp_path / "visual-cache.jsonl").exists()


# --------------------------------------------------------------------------- #
# Fastino GLiDE, model pins and aliases (issue #438)
# --------------------------------------------------------------------------- #

FASTINO_KEY = "SENTINEL-fastino-do-not-leak-51ab"  # noqa: S105 - a test fixture
FASTINO_QUESTIONS = {
    "flag": {
        "type": "noul",
        "instructions": {"question": "Is `note` urgent?", "policy": "Judge the text only."},
    },
    "risk": {
        "type": "score",
        "instructions": "How risky is `note`?",
        "criteria": ["low", "medium", "high"],
    },
}
FASTINO_ANSWERS = {
    "flag": {"type": "noul", "noul": 0.91},
    "risk": {
        "type": "score",
        "score": 2,
        "expected_level": 1.75,
        "confidence": 0.8,
        "probabilities": {"0": 0.05, "1": 0.15, "2": 0.8},
    },
}


def _fastino_env(**values: str | None):
    return _env(FASTINO_API_KEY=FASTINO_KEY, **values)


def test_fastino_glide_adapter_normalizes_noul_criteria_and_score_expected_level(
    tmp_path: Path,
) -> None:
    asked = json.loads(json.dumps(FASTINO_QUESTIONS))
    opener = FakeOpener(_ok(FASTINO_ANSWERS, model="fastino/GLiDE"))
    result = _ask(
        opener, asked, provider="fastino", getenv=_fastino_env(),
        state={"note": "ship it", "api_key": "inert-example-value"},
    )
    request = opener.requests[0]
    assert request.full_url == "https://api.fastino.ai/v1/systemone"
    sent = {name.lower(): value for name, value in request.header_items()}
    assert sent["x-api-key"] == FASTINO_KEY
    assert "authorization" not in sent
    body = opener.body()
    assert set(body) == {"model", "state", "questions"}
    assert body["model"] == "fastino/GLiDE"
    assert body["state"] == {"note": "ship it", "api_key": "[REDACTED]"}
    assert body["questions"]["flag"]["criteria"] == {"true": "Yes", "false": "No"}
    assert body["questions"]["flag"]["instructions"] == (
        "Is `note` urgent?\n\nPolicy:\nJudge the text only."
    )
    assert "criteria" not in asked["flag"], "the caller's questions must not be edited"
    risk = result.answers["risk"]
    assert (risk.level, risk.expected_level, risk.confidence) == (2, 1.75, 0.8)
    assert risk.value == pytest.approx(1.75)
    assert risk.probabilities == {"0": 0.05, "1": 0.15, "2": 0.8}
    assert result.answers["flag"].value == pytest.approx(0.91)

    # Integer keys, as a caller replaying an in-memory answer would hold them.
    parsed = sc.parse_answer(
        "risk", {"type": "score", "expected_level": 0.4, "probabilities": {0: 0.7, 1: 0.3}},
        asked["risk"], provider="fastino",
    )
    assert (parsed.level, parsed.expected_level) == (0, 0.4)
    assert parsed.probabilities == {"0": 0.7, "1": 0.3}

    # Explicit criteria survive.
    explicit = {"flag": {"type": "noul", "instructions": "q", "criteria": {"true": "a", "false": "b"}}}
    prepared = sc.build_request("s", explicit, provider="fastino", getenv=_fastino_env())
    assert prepared.body["questions"]["flag"]["criteria"] == {"true": "a", "false": "b"}

    # The shared preparation boundary: truncation, and the private token.
    big = sc.build_request(
        {"tool_output": "x" * 400_000, "note": "kept"}, explicit, provider="fastino",
        getenv=_fastino_env(),
    )
    assert big.body["state"] == {"note": "kept"}
    assert "drop_tool_outputs" in big.truncation
    forged = dataclasses.replace(prepared, prepared=None)
    untouched = FakeOpener()
    with pytest.raises(sc.SystemOneError, match="prepare_state"):
        sc._send(forged, key=FASTINO_KEY, urlopen=untouched, timeout=1.0)
    assert untouched.calls == 0

    # Refusals that send nothing.
    quiet = FakeOpener()
    with pytest.raises(sc.SystemOneConfigError, match="FASTINO_API_KEY"):
        _ask(quiet, explicit, provider="fastino")
    with pytest.raises(sc.SystemOneRequestError, match="text only"):
        _ask(quiet, explicit, provider="fastino", images=[make_png(64, 64)], getenv=_fastino_env())
    with pytest.raises(sc.SystemOneRequestError):
        _ask(quiet, {"b": {"type": "box", "instructions": "q"}}, provider="fastino",
             getenv=_fastino_env())
    assert quiet.calls == 0

    # A body that cannot be believed.
    risk_only = {"risk": asked["risk"]}
    for bad in (
        b"not json",
        _ok({"risk": {"type": "score", "score": 1, "expected_level": "high"}}),
        _ok({"risk": {"type": "score", "score": 1, "expected_level": None}}),
        _ok({"risk": {"type": "score", "score": "1"}}),
    ):
        with pytest.raises(sc.SystemOneProtocolError) as caught:
            _ask(FakeOpener(bad), risk_only, provider="fastino", getenv=_fastino_env())
        assert FASTINO_KEY not in str(caught.value)

    # Retry vocabulary: 503 is retried, 422 is not.
    retried = FakeOpener(_http_error(503), _ok({"flag": {"type": "noul", "noul": 0.2}}))
    assert _ask(retried, explicit, provider="fastino", getenv=_fastino_env()).attempts == 2
    refused = FakeOpener(_http_error(422))
    with pytest.raises(sc.SystemOneTransportError) as stopped:
        _ask(refused, explicit, provider="fastino", getenv=_fastino_env())
    assert (refused.calls, stopped.value.attempts) == (1, 1)

    # Text cache: scoped to the provider, and never served without a recorded pin.
    def once(provider: str, model: str, value: float) -> tuple[Any, FakeOpener]:
        fake = FakeOpener(_ok({"flag": {"type": "noul", "noul": value}}, model=model))
        answer = _ask(
            fake, explicit, provider=provider, cache_dir=tmp_path, getenv=_fastino_env()
        )
        return answer, fake

    _, first = once("fastino", "fastino/GLiDE", 0.9)
    _, other = once("liquid", "d1.3-ultra", 0.1)
    replay, second = once("fastino", "fastino/GLiDE", 0.5)
    assert (first.calls, other.calls, second.calls) == (1, 1, 0)
    assert replay.answers["flag"].value == pytest.approx(0.9)
    (tmp_path / "visual-model-pins.json").unlink()
    _, unpinned = once("fastino", "fastino/GLiDE", 0.7)
    assert unpinned.calls == 1, "a cached answer with no recorded pin must be a miss"

    # Multimodal cache: the image digest is part of the key.
    images = tmp_path / "images"
    script = FakeOpener(
        _ok({"defect": {"type": "noul", "noul": 0.2}}),
        _ok({"defect": {"type": "noul", "noul": 0.8}}),
    )
    small = _ask(script, NOUL_Q, images=[make_png(64, 64)], cache_dir=images)
    large = _ask(script, NOUL_Q, images=[make_png(96, 96)], cache_dir=images)
    again = _ask(script, NOUL_Q, images=[make_png(64, 64)], cache_dir=images)
    assert script.calls == 2
    assert (small.answers["defect"].value, large.answers["defect"].value) == (0.2, 0.8)
    assert (again.transport, again.answers["defect"].value) == ("cache", 0.2)


def test_liquid_and_typesafe_model_pinning_and_alias_resolution() -> None:
    nothing = {}.get
    assert sc._typesafe.DEFAULT_MODEL == sc.TYPESAFE_DEFAULT_MODEL == "jev-1.16.0"
    assert sc.LIQUID_DEFAULT_MODEL == "d1.3-ultra"
    assert sc.resolve_model("typesafe", getenv=nothing) == "jev-1.16.0"
    assert sc.resolve_model("liquid", getenv=nothing) == "d1.3-ultra"
    assert sc.resolve_model("fastino", getenv=nothing) == "fastino/GLiDE"
    aliases = {
        "typesafe": {"jev-1.16.0": ("jev-1.16", "jev-v1.16", "v1.16")},
        "liquid": {"d1.3-ultra": ("d3.ultra", "d3-ultra", "d3")},
        "fastino": {"fastino/GLiDE": ("glide", "glide-v1.3")},
    }
    for provider, table in aliases.items():
        for wire, names in table.items():
            for name in names:
                assert sc.resolve_model(provider, name, getenv=nothing) == wire
    accepted = {
        "typesafe": ("jev-1.14.0", "jev-latest"),
        "liquid": ("d1.3-ultra", "d1.3", "d1.2-ultra", "d1.2"),
        "fastino": ("fastino/GLiDE", "fastino/GLiDE-small"),
    }
    for provider, names in accepted.items():
        for name in names:
            assert sc.resolve_model(provider, name, getenv=nothing) == name

    # Explicit argument, then environment, then default.
    variables = {
        "typesafe": ("TYPESAFE_MODEL", "jev-1.14.0", "jev-latest"),
        "liquid": ("LIQUID_MODEL", "d1.2", "d1.3"),
        "fastino": ("FASTINO_MODEL", "fastino/GLiDE-small", "fastino/GLiDE-large"),
    }
    for provider, (variable, from_env, explicit) in variables.items():
        env = {variable: from_env}.get
        assert sc.resolve_model(provider, getenv=env) == from_env
        assert sc.resolve_model(provider, explicit, getenv=env) == explicit
    assert sc.resolve_model("liquid", getenv={"LIQUID_MODEL": "d3"}.get) == "d1.3-ultra"

    # Refused before a request, with no older model substituted.
    refusals = {
        "liquid": ("d1", "d1.1", "d1-ultra", "d9"),
        "typesafe": ("gpt-example", "v9"),
        "fastino": ("fastino/other", "GLiDE"),
    }
    for provider, names in refusals.items():
        for name in names:
            opener = FakeOpener()
            with pytest.raises(sc.SystemOneConfigError):
                _ask(opener, NOUL_Q, provider=provider, model=name, getenv=_fastino_env())
            assert opener.calls == 0
    with pytest.raises(sc._typesafe.TypeSafeClientError):
        sc._typesafe.resolve_model("d1.3-ultra", getenv=nothing)
    refused = sc._typesafe.ask(
        {}, NOUL_Q, model="d1.3-ultra", transport="urllib", getenv=_env(),
        urlopen=FakeOpener(),
    )
    assert (refused.status, refused.attempted) == ("error", False)

    # Both names are recorded: what was asked for, and what answered.
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.4}}, model="d1.3-ultra"))
    result = _ask(opener, NOUL_Q, model="d3.ultra")
    assert opener.body()["model"] == "d1.3-ultra"
    assert (result.requested_model, result.resolved_model) == ("d3.ultra", "d1.3-ultra")
    opener = FakeOpener(_ok({"defect": {"type": "noul", "noul": 0.4}}, model="jev-1.16.0"))
    text = sc._typesafe.ask(
        {}, NOUL_Q, model="jev-v1.16", transport="urllib", getenv=_env(), urlopen=opener
    )
    assert opener.body()["model"] == "jev-1.16.0"
    assert (text.requested_model, text.resolved_model) == ("jev-v1.16", "jev-1.16.0")
