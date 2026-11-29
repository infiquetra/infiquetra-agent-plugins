"""Tests for the visual verdict ledger and the visual answer cache (issue #382).

Every test writes under ``tmp_path``. None reads the real home directory.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
LOG_PATH = REPO_ROOT / "plugins/fleet-core/scripts/fleet_commons/visual_verdict_log.py"
CLIENT_PATH = REPO_ROOT / "plugins/fleet-core/scripts/fleet_commons/systemone_client.py"

SENTINEL_SECRET = "ghp_" + "Z9" * 18  # noqa: S105 - shaped like a token, inert


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


vlog = _load("visual_verdict_log_under_test", LOG_PATH)
client = _load("systemone_client_for_log_tests", CLIENT_PATH)

REFERENCE = (
    b"\x89PNG\r\n\x1a\n"
    + b"\x00\x00\x00\x0dIHDR"
    + (1440).to_bytes(4, "big")
    + (900).to_bytes(4, "big")
    + b"\x08\x06\x00\x00\x00"
    + b"reference-pixels"
)
CANDIDATE = REFERENCE.replace(b"reference-pixels", b"candidate-pixels")
QUESTIONS = {
    "matches": {"type": "noul", "instructions": "Does the second image match the first?"},
    "polish": {"type": "score", "instructions": "How polished?", "criteria": ["low", "high"]},
}
ANSWERS = {
    "matches": {"type": "noul", "noul": 0.91},
    "polish": {"type": "score", "score": 0.8, "confidence": 0.7},
}


def _images() -> list[dict[str, Any]]:
    return [
        vlog.describe_image(client.inspect_image(REFERENCE, 0), role="reference"),
        vlog.describe_image(client.inspect_image(CANDIDATE, 1), role="candidate"),
    ]


def _verdict(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "decision_id": "visual-review:home-page",
        "images": _images(),
        "questions": QUESTIONS,
        "answers": ANSWERS,
        "provider": "liquid",
        "requested_model": "d1.2-ultra",
        "resolved_model": "d1.2-ultra",
        "verdict": "PASS",
        "rationale": "Spacing matches the reference.",
        "directory": tmp_path,
        "clock": lambda: 1_764_400_000.0,
    }
    kwargs.update(overrides)
    return vlog.record_visual_verdict(**kwargs)


def test_default_directory_and_override() -> None:
    assert vlog.log_dir(lambda _name: None) == (Path.home() / ".config" / "infiquetra" / "reviews")
    assert vlog.log_dir({vlog.LOG_DIR_ENV: "/tmp/visual-example"}.get) == Path(
        "/tmp/visual-example"
    )
    assert vlog.VERDICT_FILENAME == "visual-verdicts.jsonl"


def test_verdict_record_is_keyed_by_digests_and_question_hash(tmp_path: Path) -> None:
    record = _verdict(tmp_path)
    assert record["kind"] == "visual_verdict"
    assert record["reference_sha256"] == hashlib.sha256(REFERENCE).hexdigest()
    assert record["candidate_sha256"] == hashlib.sha256(CANDIDATE).hexdigest()
    assert record["questions_hash"] == vlog.digest(QUESTIONS)
    assert record["images"][0] == {
        "role": "reference",
        "sha256": hashlib.sha256(REFERENCE).hexdigest(),
        "format": "png",
        "width": 1440,
        "height": 900,
        "byte_size": len(REFERENCE),
        "patches": 45 * 29,
    }
    assert record["answers"] == ANSWERS
    assert len(record["verdict_hash"]) == 64
    records, skipped = vlog.read_visual_verdicts(tmp_path)
    assert (records, skipped) == ([record], 0)


def test_override_links_to_its_verdict(tmp_path: Path) -> None:
    verdict = _verdict(tmp_path)
    override = vlog.record_visual_override(
        verdict_hash=verdict["verdict_hash"],
        chosen="FAIL",
        rationale="The header overlaps the logo at 1440 wide.",
        directory=tmp_path,
    )
    assert override["kind"] == "visual_override"
    records, _ = vlog.read_visual_verdicts(tmp_path)
    assert [r["kind"] for r in records] == ["visual_verdict", "visual_override"]
    assert records[1]["verdict_hash"] == verdict["verdict_hash"]
    with pytest.raises(vlog.VisualLogError, match="64-character"):
        vlog.record_visual_override(verdict_hash="nope", chosen="FAIL", directory=tmp_path)


def test_ledger_is_append_only(tmp_path: Path) -> None:
    _verdict(tmp_path)
    first = (tmp_path / vlog.VERDICT_FILENAME).read_bytes()
    _verdict(tmp_path, decision_id="visual-review:settings")
    second = (tmp_path / vlog.VERDICT_FILENAME).read_bytes()
    assert second.startswith(first)
    assert second.count(b"\n") == 2


def test_truncated_final_line_is_tolerated_and_not_glued_onto(tmp_path: Path) -> None:
    _verdict(tmp_path)
    path = tmp_path / vlog.VERDICT_FILENAME
    with path.open("ab") as handle:
        handle.write(b'{"kind": "visual_verdict", "decision_')  # killed mid-write
    records, skipped = vlog.read_visual_verdicts(tmp_path)
    assert (len(records), skipped) == (1, 1)
    _verdict(tmp_path, decision_id="after-crash")
    records, skipped = vlog.read_visual_verdicts(tmp_path)
    assert [r["decision_id"] for r in records] == ["visual-review:home-page", "after-crash"]
    assert skipped == 1


def test_no_image_bytes_base64_or_secret_reaches_the_ledger(tmp_path: Path) -> None:
    _verdict(tmp_path, rationale=f"Checked with token={SENTINEL_SECRET}")
    text = (tmp_path / vlog.VERDICT_FILENAME).read_text(encoding="utf-8")
    assert SENTINEL_SECRET not in text
    assert base64.b64encode(REFERENCE).decode() not in text
    assert "reference-pixels" not in text


@pytest.mark.parametrize(
    "answers",
    [
        {"matches": {"type": "noul", "noul": 0.9, "echo": b"\x89PNG"}},
        {"matches": {"type": "noul", "noul": 0.9, "echo": "data:image/png;base64,AAAA"}},
        {"matches": {"type": "noul", "noul": 0.9, "echo": "A" * 400}},
    ],
)
def test_records_carrying_image_data_are_refused(tmp_path: Path, answers: Any) -> None:
    with pytest.raises(vlog.VisualLogError):
        _verdict(tmp_path, answers=answers)
    assert not (tmp_path / vlog.VERDICT_FILENAME).exists()


def test_image_descriptions_drop_extra_fields_and_need_a_digest() -> None:
    info = client.inspect_image(REFERENCE).to_dict()
    info["data_base64"] = base64.b64encode(REFERENCE).decode()
    described = vlog.describe_image(info, role="reference")
    assert "data_base64" not in described
    with pytest.raises(vlog.VisualLogError, match="SHA-256"):
        vlog.describe_image({**info, "sha256": "abc"}, role="reference")


def test_cache_key_refuses_anything_but_digests() -> None:
    with pytest.raises(vlog.VisualLogError):
        vlog.cache_key(
            provider="liquid",
            requested_model="d1.2-ultra",
            image_digests=[base64.b64encode(REFERENCE).decode()],
            state="s",
            questions=QUESTIONS,
        )


def _key(alias: str = "d1.2-ultra", provider: str = "liquid") -> Any:
    return vlog.cache_key(
        provider=provider,
        requested_model=alias,
        image_digests=[hashlib.sha256(REFERENCE).hexdigest()],
        state="s",
        questions=QUESTIONS,
    )


def test_cache_round_trip(tmp_path: Path) -> None:
    vlog.cache_store(
        _key(), {"raw_answers": ANSWERS}, resolved_model="d1.2-ultra", directory=tmp_path
    )
    hit = vlog.cache_lookup(_key(), directory=tmp_path)
    assert hit is not None and hit["raw_answers"] == ANSWERS
    assert hit["resolved_model"] == "d1.2-ultra"
    assert vlog.read_pins(tmp_path) == {"liquid:d1.2-ultra": "d1.2-ultra"}


def test_alias_shift_invalidates_only_that_alias(tmp_path: Path) -> None:
    vlog.cache_store(
        _key(), {"raw_answers": ANSWERS}, resolved_model="d1.2-ultra-2026-11", directory=tmp_path
    )
    vlog.cache_store(
        _key("d1.2"), {"raw_answers": ANSWERS}, resolved_model="d1.2-2026-11", directory=tmp_path
    )
    vlog.cache_store(
        _key("jev-latest", "typesafe"),
        {"raw_answers": ANSWERS},
        resolved_model="jev-1.14.0",
        directory=tmp_path,
    )
    # A lookup that already knows the alias moved treats the bucket as stale.
    assert (
        vlog.cache_lookup(_key(), directory=tmp_path, current_resolved_model="d1.2-ultra-2026-12")
        is None
    )
    dropped = vlog.reconcile_resolved_model(
        "liquid", "d1.2-ultra", "d1.2-ultra-2026-12", directory=tmp_path
    )
    assert dropped == 1
    assert vlog.cache_lookup(_key(), directory=tmp_path) is None
    assert vlog.cache_lookup(_key("d1.2"), directory=tmp_path) is not None
    assert vlog.cache_lookup(_key("jev-latest", "typesafe"), directory=tmp_path) is not None
    # An unchanged resolution drops nothing.
    assert vlog.reconcile_resolved_model("liquid", "d1.2", "d1.2-2026-11", directory=tmp_path) == 0


def test_client_invalidates_the_alias_when_the_resolved_model_shifts(tmp_path: Path) -> None:
    import io

    class _Response(io.BytesIO):
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    served = iter(["d1.2-ultra-2026-11", "d1.2-ultra-2026-12"])
    calls: list[int] = []

    def urlopen(_request: Any, timeout: float | None = None) -> Any:
        calls.append(1)
        body = {"model": next(served), "answers": {"matches": {"type": "noul", "noul": 0.9}}}
        return _Response(json.dumps(body).encode())

    question = {"matches": QUESTIONS["matches"]}
    env = {"LIQUID_API_KEY": "inert-example-key"}.get
    common = {"urlopen": urlopen, "getenv": env, "cache_dir": tmp_path, "sleep": lambda _s: None}
    client.ask("first", question, **common)
    client.ask("second", question, **common)
    assert len(calls) == 2
    assert vlog.read_pins(tmp_path) == {"liquid:d1.2-ultra": "d1.2-ultra-2026-12"}
    records = [
        json.loads(line)
        for line in (tmp_path / vlog.CACHE_FILENAME).read_text(encoding="utf-8").splitlines()
    ]
    assert [r["resolved_model"] for r in records] == ["d1.2-ultra-2026-12"]


def _real_png_base64() -> str:
    """A real PNG with random pixels, base64-encoded: over 4,000 characters."""
    import random
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    width = height = 40
    rng = random.Random(382)
    rows = b"".join(b"\x00" + rng.randbytes(width * 3) for _ in range(height))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )
    encoded = base64.b64encode(png).decode()
    assert len(encoded) > 4000
    assert client.inspect_image(png).format == "png"
    return encoded


@pytest.mark.parametrize("field", ["answers", "rationale", "label"])
def test_a_real_base64_png_is_refused_before_redaction_can_hide_it(
    tmp_path: Path, field: str
) -> None:
    encoded = _real_png_base64()
    # The redactor alone would chop this into pieces short enough to pass.
    chopped = vlog._typesafe.redact_text(encoded)
    assert vlog._BASE64_RUN.search(chopped) is None
    values = {
        "answers": {"answers": {"matches": {"type": "noul", "noul": 0.9, "echo": encoded}}},
        "rationale": {"rationale": f"Looked at {encoded}"},
        "label": {"label": {"note": encoded}},
    }[field]
    with pytest.raises(vlog.VisualLogError, match="image data"):
        _verdict(tmp_path, **values)
    assert not (tmp_path / vlog.VERDICT_FILENAME).exists()


def test_an_override_carrying_a_real_base64_png_is_refused(tmp_path: Path) -> None:
    encoded = _real_png_base64()
    verdict = _verdict(tmp_path)
    before = (tmp_path / vlog.VERDICT_FILENAME).read_bytes()
    for kwargs in ({"chosen": encoded}, {"chosen": "FAIL", "rationale": encoded}):
        with pytest.raises(vlog.VisualLogError, match="image data"):
            vlog.record_visual_override(
                verdict_hash=verdict["verdict_hash"], directory=tmp_path, **kwargs
            )
    assert (tmp_path / vlog.VERDICT_FILENAME).read_bytes() == before
