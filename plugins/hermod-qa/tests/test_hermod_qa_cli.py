"""Contract tests for scripts/hermod_qa_cli.py.

Every test is offline: an autouse fixture makes any socket connection fail the test. The repro
tests replace the Playwright runner with a recorder, so no script ever executes.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

PACKAGE = Path(__file__).resolve().parents[1]
FIXTURE = PACKAGE / "tests" / "fixtures" / "repro-f1"
_spec = importlib.util.spec_from_file_location(
    "hermod_qa_cli", PACKAGE / "scripts" / "hermod_qa_cli.py"
)
assert _spec and _spec.loader
cli = importlib.util.module_from_spec(_spec)
sys.modules["hermod_qa_cli"] = cli
_spec.loader.exec_module(cli)

# The key team-hermod's clean_reset_runner signed the fixture with. A test value, not a secret.
FIXTURE_KEY = b"hermod-qa-test-only-key-not-secret"
FIXTURE_KEY_ID = "hermod-qa-fixture"
# Produced by team-hermod tools/repro/clean_reset_runner.build_signed_manifest at 3853f28.
FIXTURE_SIGNATURE = "3a1c8eb410aec05fdae7d7bfb3b426a64ec7eee5d8f211071892e0f942af2a9c"
ENV = {
    "HERMOD_REPRO_SIGNING_KEY": FIXTURE_KEY.hex(),
    "HERMOD_REPRO_SIGNING_KEY_ID": FIXTURE_KEY_ID,
    "PATH": "/usr/bin:/bin",
    "QA_FIXTURE_PARENT_A_EMAIL": "qa-elli-r1-parent-a@example.test",
    "GITHUB_TOKEN": "must-not-reach-the-repro",
}
HOST = "app.nonprod.campps.infiquetra.com"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("hermod_qa_cli tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


REPORT_ENV = "PLAYWRIGHT_JSON_OUTPUT_NAME"
ASSERTION = {"message": "Error: expect(locator).toBeVisible() failed"}


def selected_file(argv: list[str]) -> Path:
    """The file a Playwright file-filter argument names, raw path or ``/^escaped$/`` form."""
    arg = argv[4]
    match = re.fullmatch(r"/\^(.*)\$/", arg)
    return Path(re.sub(r"\\(.)", r"\1", match.group(1)) if match else arg)


def playwright_report(entry: Path, statuses: list[str], *, errors: list | None = None) -> dict:
    """A Playwright JSON-reporter document for ``entry``: one test per status."""
    tests = [
        {"results": [{"status": st, "errors": [ASSERTION] if st == "failed" else []}]}
        for st in statuses
    ]
    spec = {"title": "F", "file": entry.name, "tests": tests}
    suite = {"title": entry.name, "file": entry.name, "specs": [spec], "suites": []}
    return {
        "config": {"rootDir": str(entry.parent)},
        "suites": [suite] if statuses else [],
        "errors": errors or [],
        "stats": {},
    }


class Recorder:
    """Stands in for subprocess.run like Playwright would: an exit status and a JSON report.

    Each outcome is "failed" (an assertion failed, exit 1), "passed" (exit 0), an int (that exit
    status with no report, like 127 for a missing npx), or a callable taking (argv, kwargs).
    """

    def __init__(self, outcomes: list | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.outcomes = outcomes or ["failed", "failed", "failed"]

    def __call__(self, argv: list[str], **kwargs: object) -> SimpleNamespace:
        self.calls.append({"argv": argv, **kwargs})
        outcome = self.outcomes[len(self.calls) - 1]
        if callable(outcome):
            return outcome(argv, kwargs)
        if isinstance(outcome, int):
            return SimpleNamespace(returncode=outcome, stdout=b"", stderr=b"npx: not found\n")
        report_path = _dict_get(kwargs.get("env"), REPORT_ENV)
        if report_path:
            report = playwright_report(selected_file(argv), [outcome])
            Path(report_path).write_text(json.dumps(report), encoding="utf-8")
        return SimpleNamespace(returncode=1 if outcome == "failed" else 0, stdout=b"", stderr=b"")


def _dict_get(value: object, key: str) -> str | None:
    return value.get(key) if isinstance(value, dict) else None


def run(argv: list[str], env: dict[str, str] | None = None, runner: Recorder | None = None):
    return cli.main(argv, environ=ENV if env is None else env, runner=runner or Recorder())


# ----------------------------------------------------------------------------------- repro


def materialize_fixture(tmp_path: Path) -> Path:
    """Copy the signed fixture bundle, giving its spec the name team-hermod signed.

    The repository refuses TypeScript sources outside a Claude adapter, so the spec is committed
    with a ``.fixture`` suffix; the signature covers the real ``.spec.ts`` path.
    """
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURE / "bundle", bundle)
    for stored in bundle.rglob("*.fixture"):
        stored.rename(stored.with_suffix(""))
    return bundle


def copy_fixture(tmp_path: Path) -> tuple[Path, Path, dict]:
    bundle = materialize_fixture(tmp_path)
    manifest = json.loads((FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    return bundle, tmp_path / "manifest.json", manifest


def write(path: Path, manifest: dict) -> Path:
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return path


def resign(manifest: dict) -> dict:
    pairs = [(e["path"], e["sha256"]) for e in manifest["entries"]]
    payload = cli.canonical_payload(pairs, manifest["entry_point"], manifest["source_uri"])
    manifest["signature"]["signature"] = cli.sign_payload(
        payload, cli.SigningKey(FIXTURE_KEY_ID, FIXTURE_KEY)
    )
    return manifest


def assert_rejected_before_staging(
    tmp_path: Path, bundle: Path, manifest_path: Path, capsys, code: str | None = None
) -> None:
    staging = tmp_path / "staging"
    runner = Recorder()
    status = run(
        [
            "repro",
            "run",
            str(manifest_path),
            "--bundle",
            str(bundle),
            "--into",
            str(staging),
            "--cwd",
            str(tmp_path),
        ],
        runner=runner,
    )
    err = capsys.readouterr().err
    assert status == 2, err
    assert "REJECTED" in err
    if code:
        assert f"{code}:" in err, err
    assert not staging.exists(), "nothing may be staged before verification passes"
    assert runner.calls == [], "no script may run before verification passes"
    assert FIXTURE_KEY.hex() not in err


def test_canonical_payload_is_byte_identical_to_team_hermod(tmp_path: Path) -> None:
    bundle = materialize_fixture(tmp_path)
    manifest = json.loads((FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    pairs = [(e["path"], e["sha256"]) for e in manifest["entries"]]
    payload = cli.canonical_payload(pairs, manifest["entry_point"], manifest["source_uri"])
    assert payload == (FIXTURE / "canonical-payload.txt").read_bytes()
    key = cli.SigningKey(FIXTURE_KEY_ID, FIXTURE_KEY)
    assert cli.sign_payload(payload, key) == FIXTURE_SIGNATURE == manifest["signature"]["signature"]
    assert manifest["signature"] == {
        "version": 1,
        "signature_alg": "hmac-sha256",
        "key_id": FIXTURE_KEY_ID,
        "signature": FIXTURE_SIGNATURE,
    }
    # The plugin's own signer produces the same manifest core as team-hermod's.
    rebuilt = cli.build_signed_manifest(
        bundle,
        manifest["entry_point"],
        manifest["source_uri"],
        key,
        build="campps-web-app@0a1b2c3",
        persona="parent-a",
        model="fixture-model-1",
        run_label="elli-r1",
        captured_at="2026-12-15T00:00:00+00:00",
    )
    assert rebuilt == manifest


def test_team_hermod_signed_fixture_verifies(tmp_path: Path, capsys) -> None:
    bundle = materialize_fixture(tmp_path)
    status = run(["repro", "verify", str(FIXTURE / "manifest.json"), "--bundle", str(bundle)])
    assert status == 0
    assert "OK: 2 files, entry point repro/F1-0a1b2c3d4e5f.spec.ts" in capsys.readouterr().out


GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.test",
    "GIT_COMMITTER_NAME": "fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.test",
}
THREE_OF_THREE = {"finding_id": "F9", "runs": [{"reproduced": True}] * 3, "score": "3/3"}
REPO_ORIGIN = "tests/regression/hermod/F9/"
S3_ORIGIN = "s3://infiquetra-qa-artifacts-477152411873/repro/F9/run-1/"
ENTRY = "repro/F9.spec.ts"


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, env=GIT_ENV, check=True, capture_output=True)


def make_bundle(root: Path, result: dict | str | None = THREE_OF_THREE) -> Path:
    (root / "repro").mkdir(parents=True)
    (root / ENTRY).write_text("test('F9', async () => {});\n")
    (root / "runs" / "1").mkdir(parents=True)
    (root / "runs" / "1" / "console.txt").write_text("expected heading missing\n")
    if result is not None:
        text = json.dumps(result) if isinstance(result, dict) else result
        (root / "result.json").write_text(text)
    return root


def sign(bundle: Path, source_uri: str) -> dict:
    return cli.build_signed_manifest(
        bundle,
        ENTRY,
        source_uri,
        cli.SigningKey(FIXTURE_KEY_ID, FIXTURE_KEY),
        build="b",
        persona="p",
        model="m",
        run_label="elli-r2",
        captured_at="2026-12-15T00:00:00+00:00",
    )


def repo_bundle(tmp_path: Path, *, commit: bool = True) -> tuple[Path, Path, Path]:
    """A repro bundle held in a Git checkout at its signed tests/ origin."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    bundle = make_bundle(repo / REPO_ORIGIN.rstrip("/"))
    manifest_path = write(tmp_path / "manifest.json", sign(bundle, REPO_ORIGIN))
    if commit:
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "repro")
    return repo, bundle, manifest_path


def s3_bundle(tmp_path: Path, result: dict | str | None = THREE_OF_THREE) -> tuple[Path, Path]:
    """A repro bundle downloaded from the trusted bucket, with its result file."""
    bundle = make_bundle(tmp_path / "bundle", result)
    return bundle, write(tmp_path / "manifest.json", sign(bundle, S3_ORIGIN))


def repro(
    cmd: str,
    manifest_path: Path,
    bundle: Path,
    staging: Path | None = None,
    cwd: Path | None = None,
    *,
    runner: Recorder | None = None,
    env: dict[str, str] | None = None,
) -> int:
    argv = ["repro", cmd, str(manifest_path), "--bundle", str(bundle)]
    if cmd != "verify":
        argv += ["--into", str(staging), "--cwd", str(cwd)]
    return run(argv, env=env, runner=runner)


def test_signed_round_trip_stages_and_runs_three_times(tmp_path: Path, capsys) -> None:
    repo, bundle, manifest_path = repo_bundle(tmp_path)
    staging = repo / "tests" / "hermod-repro" / "F9"

    assert repro("verify", manifest_path, bundle) == 0
    runner = Recorder(["failed", "failed", "failed"])
    status = repro("run", manifest_path, bundle, staging, repo, runner=runner)
    out = capsys.readouterr().out
    assert status == 1  # the defect reproduced: the fail-first state
    assert "score 3/3 reproduced" in out
    for path in (ENTRY, "runs/1/console.txt", "result.json"):
        assert (staging / path).read_bytes() == (bundle / path).read_bytes()
    assert len(runner.calls) == 3
    call = runner.calls[0]
    assert call["argv"][:4] == ["npx", "--no-install", "playwright", "test"]
    assert selected_file(call["argv"]) == (staging / ENTRY).resolve()
    assert "--retries=0" in call["argv"] and "--reporter=json" in call["argv"]
    assert call["cwd"] == str(repo.resolve())
    assert call["capture_output"] is True
    env = call["env"]
    assert "HERMOD_REPRO_SIGNING_KEY" not in env and "GITHUB_TOKEN" not in env
    assert env["QA_FIXTURE_PARENT_A_EMAIL"] == ENV["QA_FIXTURE_PARENT_A_EMAIL"]

    fixed = repo / "tests" / "hermod-repro" / "F9-after-fix"
    status = repro("run", manifest_path, bundle, fixed, repo, runner=Recorder(["passed"] * 3))
    assert status == 0
    assert "score 0/3 reproduced" in capsys.readouterr().out


def test_stage_prints_the_fail_first_command(tmp_path: Path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    repo = tmp_path / "my repo"  # a space: the printed command must stay one argument per path
    repo.mkdir()
    staging = repo / "tests" / "hermod repro" / "F1"
    assert repro("stage", manifest_path, bundle, staging, repo) == 0
    out = capsys.readouterr().out
    assert "STAGED: 2 verified files" in out
    command = out.split("fail-first: ", 1)[1].strip()
    words = shlex.split(command)
    assert words[:3] == ["cd", str(repo.resolve()), "&&"]
    assert words[3:7] == ["npx", "--no-install", "playwright", "test"]
    assert selected_file(words[3:]) == (staging / manifest["entry_point"]).resolve()
    assert sorted(p.relative_to(staging).as_posix() for p in staging.rglob("*") if p.is_file()) == [
        "repro/F1-0a1b2c3d4e5f.spec.ts",
        "result.json",
    ]


def test_tampered_file_is_rejected_before_staging(tmp_path: Path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    (bundle / "result.json").write_text('{"score": "0/3"}\n')
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "digest_mismatch")


def test_entry_order_in_the_manifest_does_not_change_the_signature(tmp_path: Path) -> None:
    # team-hermod signs the pairs sorted by path, so listing them in another order still verifies.
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    manifest["entries"].reverse()
    assert [e["path"] for e in manifest["entries"]] != sorted(
        e["path"] for e in manifest["entries"]
    )
    write(manifest_path, manifest)
    assert run(["repro", "verify", str(manifest_path), "--bundle", str(bundle)]) == 0


def test_verify_alone_rejects_a_tampered_file(tmp_path: Path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    spec = bundle / manifest["entry_point"]
    spec.write_bytes(spec.read_bytes().replace(b"toBeVisible", b"toBeHidden"))
    assert run(["repro", "verify", str(manifest_path), "--bundle", str(bundle)]) == 2
    assert "digest_mismatch:" in capsys.readouterr().err


def test_tampered_manifest_digest_is_rejected_before_staging(tmp_path: Path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    manifest["entries"][1]["sha256"] = hashlib.sha256(b"something else").hexdigest()
    write(manifest_path, manifest)
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "bad_signature")


def test_swapped_paths_with_identical_digests_are_rejected(tmp_path: Path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    first, second = manifest["entries"]
    first["path"], second["path"] = second["path"], first["path"]
    a, b = bundle / first["path"], bundle / second["path"]
    a_bytes, b_bytes = b.read_bytes(), a.read_bytes()  # swap the files on disk to match
    a.write_bytes(a_bytes)
    b.write_bytes(b_bytes)
    write(manifest_path, manifest)
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "bad_signature")


def test_renamed_path_is_rejected(tmp_path: Path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    (bundle / "result.json").rename(bundle / "result-renamed.json")
    manifest["entries"][1]["path"] = "result-renamed.json"
    write(manifest_path, manifest)
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "bad_signature")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda m: m.pop("signature"), "unsigned"),
        (lambda m: m["signature"].update(signature=""), "unsigned"),
        (lambda m: m["signature"].update(signature="zz" * 32), "bad_signature"),
        (lambda m: m["signature"].update(signature="0" * 64), "bad_signature"),
        (lambda m: m["signature"].update(signature="ab" * 16), "bad_signature"),
        (lambda m: m["signature"].update(signature_alg="hmac-sha1"), "signature_alg"),
        (lambda m: m["signature"].update(version=2), "signature_version"),
        (lambda m: m["signature"].update(key_id="someone-else"), "missing_key"),
        (lambda m: m["signature"].pop("key_id"), "missing_key"),
    ],
    ids=[
        "no-block",
        "empty",
        "not-hex",
        "forged",
        "short",
        "algorithm",
        "version",
        "unknown-key-id",
        "no-key-id",
    ],
)
def test_missing_empty_or_invalid_signatures_are_rejected(tmp_path, capsys, change, code) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    change(manifest)
    write(manifest_path, manifest)
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, code)


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"HERMOD_REPRO_SIGNING_KEY": FIXTURE_KEY.hex()},
        {"HERMOD_REPRO_SIGNING_KEY": "not-hex", "HERMOD_REPRO_SIGNING_KEY_ID": FIXTURE_KEY_ID},
        {"HERMOD_REPRO_SIGNING_KEY": "ab" * 8, "HERMOD_REPRO_SIGNING_KEY_ID": FIXTURE_KEY_ID},
        {"HERMOD_REPRO_SIGNING_KEY": ("cd" * 32), "HERMOD_REPRO_SIGNING_KEY_ID": FIXTURE_KEY_ID},
    ],
    ids=["none", "no-id", "not-hex", "too-short", "wrong-key"],
)
def test_missing_or_wrong_signing_key_is_rejected(tmp_path, capsys, env) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    staging = tmp_path / "staging"
    runner = Recorder()
    status = repro("run", manifest_path, bundle, staging, tmp_path, runner=runner, env=env)
    assert status == 2
    assert not staging.exists() and runner.calls == []
    err = capsys.readouterr().err
    assert ("missing_key" in err) or ("bad_signature" in err)
    assert "cd" * 32 not in err


@pytest.mark.parametrize(
    ("uri", "code"),
    [
        (
            "https://infiquetra-qa-artifacts-477152411873.s3.amazonaws.com/repro/F1/",
            "untrusted_origin",
        ),
        ("s3://some-other-bucket/repro/F1/", "untrusted_origin"),
        ("s3://infiquetra-qa-artifacts-477152411873evil/repro/F1/", "untrusted_origin"),
        ("s3://infiquetra-qa-artifacts-477152411873/", "untrusted_origin"),
        ("s3://infiquetra-qa-artifacts-477152411873/repro/F1/?versionId=1", "untrusted_origin"),
        ("s3://infiquetra-qa-artifacts-477152411873/repro/../../x/", "path_traversal"),
        ("tests/", "untrusted_origin"),
        ("tests/../etc/", "path_traversal"),
        ("/abs/tests/F1/", "untrusted_origin"),
        ("file:///tmp/F1/", "untrusted_origin"),
        ("", "untrusted_origin"),
    ],
)
def test_untrusted_origins_are_rejected_even_when_validly_signed(tmp_path, capsys, uri, code):
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    manifest["source_uri"] = manifest["evidence_root"] = uri
    write(manifest_path, resign(manifest))  # a valid signature never makes an origin trusted
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, code)


@pytest.mark.parametrize(
    "bad_path",
    ["../outside.spec.ts", "/etc/passwd", "repro\\F1.spec.ts", "repro/./F1.spec.ts", "C:/x.ts"],
)
def test_traversal_paths_are_rejected(tmp_path, capsys, bad_path) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    manifest["entries"][1]["path"] = bad_path
    write(manifest_path, manifest)
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "path_traversal")


def test_symlink_escape_is_rejected(tmp_path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_bytes((bundle / "result.json").read_bytes())
    (bundle / "result.json").unlink()
    (bundle / "result.json").symlink_to(outside)  # same bytes, same digest, outside the bundle
    write(manifest_path, manifest)
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "path_traversal")


def test_symlinked_directory_in_the_bundle_is_rejected(tmp_path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (bundle / "linked").symlink_to(elsewhere, target_is_directory=True)
    write(manifest_path, manifest)
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "path_traversal")


def test_unlisted_and_duplicate_files_are_rejected(tmp_path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    (bundle / "extra.sh").write_text("echo smuggled\n")
    write(manifest_path, manifest)
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "unlisted_file")

    bundle2, manifest_path2, manifest2 = copy_fixture(tmp_path / "dup")
    manifest2["entries"].append(dict(manifest2["entries"][1]))
    write(manifest_path2, manifest2)
    assert_rejected_before_staging(tmp_path / "dup", bundle2, manifest_path2, capsys)


def test_duplicate_json_keys_are_rejected(tmp_path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    text = json.dumps(manifest)
    forged = text[:-1] + ', "source_uri": "https://evil.example/x"}'
    manifest_path.write_text(forged, encoding="utf-8")
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "malformed")


def test_staging_must_be_empty_outside_the_bundle_and_not_a_symlink(tmp_path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "keep.txt").write_text("x")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "target", target_is_directory=True)
    for staging in (busy, bundle / "inside", link):
        runner = Recorder()
        status = repro("run", manifest_path, bundle, staging, tmp_path, runner=runner)
        assert status == 2 and runner.calls == []
    assert sorted(p.name for p in busy.iterdir()) == ["keep.txt"]
    assert not (bundle / "inside").exists() and not (tmp_path / "target").exists()
    capsys.readouterr()


def test_run_refuses_an_entry_point_that_is_not_a_playwright_spec(tmp_path, capsys) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "repro.sh").write_text("echo hi\n")
    manifest = cli.build_signed_manifest(
        bundle,
        "repro.sh",
        "tests/regression/F2/",
        cli.SigningKey(FIXTURE_KEY_ID, FIXTURE_KEY),
        build="b",
        persona="p",
        model="m",
        run_label="r",
        captured_at="2026-12-15T00:00:00+00:00",
    )
    manifest_path = write(tmp_path / "manifest.json", manifest)
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "entry_point")


# -------------------------------------------------------------------------------- manifest


def valid_manifest(archetype: str = "web") -> dict:
    return cli.starter_manifest(f"infiquetra/example-{archetype}", [archetype], f"https://{HOST}")


def dump(data: dict) -> str:
    return yaml.safe_dump(data, sort_keys=False)


def problems(data: dict | str, allowed: frozenset[str] | None = None) -> str:
    text = data if isinstance(data, str) else dump(data)
    return "\n".join(d.message for d in cli.validate_text(text, allowed_hosts=allowed))


def test_vendored_schema_is_team_hermods_pinned_schema() -> None:
    raw = cli.SCHEMA_PATH.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == cli.SCHEMA_SHA256
    schema = json.loads(raw)
    defs = schema["$defs"]
    assert tuple(defs["benchTag"]["enum"]) == cli.BENCH_TAGS
    assert tuple(defs["surface"]["properties"]["archetype"]["enum"]) == cli.ARCHETYPES
    assert tuple(defs["seedResetStep"]["properties"]["preset"]["enum"]) == cli.SEED_RESET_PRESETS


def test_an_altered_vendored_schema_stops_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    altered = tmp_path / "qa-manifest.v1.json"
    altered.write_bytes(cli.SCHEMA_PATH.read_bytes().replace(b'"const": 1', b'"const": 2', 1))
    monkeypatch.setattr(cli, "SCHEMA_PATH", altered)
    cli._schema_validator.cache_clear()
    try:
        manifest = tmp_path / "manifest.yaml"
        manifest.write_text(dump(valid_manifest()))
        assert run(["manifest", "validate", str(manifest)]) == 2
        assert "does not match the pinned" in capsys.readouterr().err
    finally:
        cli._schema_validator.cache_clear()


@pytest.mark.parametrize("archetype", list(cli.ARCHETYPES))
def test_starter_manifest_is_valid_for_every_archetype(archetype: str) -> None:
    assert problems(valid_manifest(archetype)) == ""


def test_starter_without_a_url_lists_it_in_needs_info() -> None:
    data = cli.starter_manifest("infiquetra/example", ["web"])
    assert "base_url" not in data["environments"]["nonprod"]
    assert cli.NEEDS_BASE_URL in {item["field"] for item in data["needs_info"]}
    assert problems(data) == ""


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("https://app.campps.infiquetra.com", "nonprod marker"),
        ("https://app.prod.campps.infiquetra.com", "production marker"),
        ("https://app.nonprod-live.campps.infiquetra.com", "production marker"),
        ("http://app.nonprod.campps.infiquetra.com", "only https"),
        ("https://10.0.0.5", "IP address"),
        ("https://localhost", "localhost"),
        ("https://app.nonprod.campps.infiquetra.com/?next=https://evil.example", "query"),
        ("https://user@app.nonprod.campps.infiquetra.com", "user info"),
        ("https://app.nonprod.campps.infiquetra.com:8443", "ports"),
    ],
)
def test_prod_and_unsafe_urls_fail_closed(url: str, reason: str) -> None:
    data = valid_manifest()
    data["environments"]["nonprod"]["base_url"] = url
    assert reason in problems(data)


def test_free_text_urls_follow_the_same_rules() -> None:
    data = valid_manifest()
    data["critical_journeys"][0]["steps"] = ["Open https://app.campps.infiquetra.com/login."]
    assert "nonprod marker" in problems(data)
    data["critical_journeys"][0]["steps"] = ["Paste javascript:alert(1) into the name field."]
    assert "'javascript:'" in problems(data)


def test_exact_allowlist_is_enforced_when_given(tmp_path: Path, capsys) -> None:
    data = valid_manifest()
    assert "allowlist" in problems(data, allowed=frozenset({"other.nonprod.example.com"}))
    assert problems(data, allowed=frozenset({HOST})) == ""
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(dump(data))
    allowlist = tmp_path / "hosts.allowlist"
    allowlist.write_text("other.nonprod.example.com\n")
    assert run(["manifest", "validate", str(manifest), "--allowlist", str(allowlist)]) == 1
    allowlist.write_text(f"{HOST}  # the CAMPPS nonprod app\n")
    assert run(["manifest", "validate", str(manifest), "--allowlist", str(allowlist)]) == 0
    assert "note:" not in capsys.readouterr().err
    allowlist.write_text("not a host name\n")
    assert run(["manifest", "validate", str(manifest), "--allowlist", str(allowlist)]) == 2


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        ({"preset": "make-target", "target": "seed;rm"}, "shell metacharacter"),
        ({"preset": "make-target", "target": "seed $(id)"}, "shell metacharacter"),
        ({"preset": "make-target", "target": "deploy-seed"}, "forbidden word"),
        ({"preset": "just-recipe", "recipe": "build"}, "seed, reset or reseed"),
        (
            {"preset": "npm-script", "package_manager": "npm", "script": "seed", "cmd": "x"},
            "never a command line",
        ),
        (
            {"preset": "make-target", "target": "seed", "workdir": "../other"},
            "inside the repository",
        ),
    ],
)
def test_seed_reset_fails_closed_on_shell_input(step: dict, reason: str) -> None:
    data = valid_manifest()
    data["seed_reset"]["steps"] = [step]
    assert reason in problems(data)


@pytest.mark.parametrize(
    ("tag", "runtime", "reason"),
    [
        ("env:prod-box", "browser", "unknown bench tag"),
        ("env:ios-device", "simulator", "physical-only"),
        ("env:web-box", "http", "cannot run on runtime"),
    ],
)
def test_invalid_bench_tags_fail_closed(tag: str, runtime: str, reason: str) -> None:
    data = valid_manifest()
    data["surfaces"][0]["targets"] = [{"bench_tag": tag, "runtime": runtime}]
    assert reason in problems(data)


def test_cross_references_yaml_safety_and_secrets() -> None:
    data = valid_manifest()
    data["critical_journeys"][0]["persona"] = "ghost"
    assert "unknown persona" in problems(data)
    assert "anchors" in problems("a: &x 1\nb: *x\n")
    assert "duplicate key" in problems("schema_version: 1\nschema_version: 1\n")
    assert "NaN" in problems(dump(valid_manifest()).replace("tier: 1", "tier: .nan"))
    leaked = valid_manifest()
    key_like = "AKIA" + "Q" * 16
    leaked["personas"][0]["notes"] = f"use key {key_like}"
    report = "\n".join(d.render("m") for d in cli.validate_text(dump(leaked), allowed_hosts=None))
    assert "looks like a secret" in report and key_like not in report


def test_symlinked_manifest_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real.yaml"
    real.write_text(dump(valid_manifest()))
    qa = tmp_path / ".qa"
    qa.mkdir()
    (qa / "manifest.yaml").symlink_to(real)
    assert "symlink" in cli.validate_file(qa / "manifest.yaml")[0].message


def test_init_writes_a_valid_manifest_and_never_overwrites(tmp_path: Path, capsys) -> None:
    target = tmp_path / ".qa" / "manifest.yaml"
    args = [
        "manifest",
        "init",
        "--repository",
        "infiquetra/campps-web-app",
        "--archetype",
        "web",
        "--archetype",
        "api",
        "--output",
        str(target),
    ]
    assert run([*args, "--base-url", f"https://{HOST}"]) == 0
    first = target.read_text()
    assert run(["manifest", "validate", str(target)]) == 0
    assert run([*args, "--base-url", f"https://{HOST}"]) == 2
    assert target.read_text() == first
    other = tmp_path / "other.yaml"
    status = run([*args[:-1], str(other), "--base-url", "https://app.campps.infiquetra.com"])
    assert status == 1 and not other.exists()
    capsys.readouterr()


# -------------------------------------------------------------------------------- dispatch


def engagement() -> dict:
    return {
        "type": "engagement",
        "title": "Parent signup",
        "system": "CAMPPS web app",
        "environment": "nonprod",
        "priority": "P1",
        "submitted_by": "campps lead",
        "bench_tags": ["env:web-box", "env:ios-sim"],
        "urls": [f"https://{HOST}/signup"],
        "build": "campps-web-app@def5678",
        "desired_outcomes": ["A parent can sign up and see only their own children."],
        "in_scope": "Signup, verification, first login.",
        "out_of_scope": "Payments.",
        "acceptance_bar": "No P0 or P1 findings.",
        "findings_repo": "infiquetra/campps-web-app",
    }


def test_engagement_envelope_matches_the_intake_contract() -> None:
    envelope = cli.build_envelope(engagement())
    assert envelope["repository"] == "infiquetra/team-hermod"
    assert envelope["title"] == "[QA engagement]: CAMPPS web app — Parent signup"
    assert envelope["labels"] == [
        "qa:intake",
        "qa:engagement",
        "status:triage",
        "priority:P1",
        "env:nonprod",
        "source:agent",
    ]
    body = envelope["body"]
    assert body.splitlines()[0] == "Bench tags: env:web-box, env:ios-sim"
    headings = [line[4:] for line in body.splitlines() if line.startswith("### ")]
    for required in (
        "System / product",
        "Environment",
        "Desired outcomes",
        "In scope",
        "Out of scope",
        "Acceptance bar / exit criteria",
        "Where should findings be filed?",
        "Submitted by",
        "Hygiene",
    ):
        assert required in headings
    assert "### Submitted by\n\nagent (campps lead)" in body
    assert "<!--" not in body


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda r: r.update(environment="staging"), "nonprod"),
        (lambda r: r.update(environment="prod"), "nonprod"),
        (lambda r: r.update(urls=["https://app.campps.infiquetra.com"]), "nonprod marker"),
        (lambda r: r.update(urls=["https://app.prod.campps.infiquetra.com"]), "production marker"),
        (lambda r: r.update(in_scope="All of https://10.1.2.3/admin"), "IP address"),
        (lambda r: r.update(notes="token: " + "x" * 20), "secret"),
        (lambda r: r.update(notes="Use ghp_" + "a" * 36), "secret"),
        (lambda r: r.update(in_scope="### Hygiene"), "Markdown structure"),
        (lambda r: r.update(in_scope="ok <!-- hermod-taken -->"), "markup"),
        (lambda r: r.update(in_scope="line one\nline two"), "one line"),
        (lambda r: r.update(in_scope="see [link](https://evil.example)"), "markup"),
        (lambda r: r.update(bench_tags=["env:prod"]), "unknown bench tag"),
        (lambda r: r.update(bench_tags=[]), "bench_tags"),
        (lambda r: r.pop("acceptance_bar"), "Acceptance bar"),
        (lambda r: r.update(run="rm -rf /"), "unknown request keys"),
        (lambda r: r.update(findings_to_retest=["#1"]), "no section"),
        (lambda r: r.update(priority="P9"), "priority"),
        (lambda r: r.update(submitted_by="x\n### Submitted by"), "submitted_by"),
        (lambda r: r.update(repository="someone/else"), "repository"),
    ],
)
def test_dispatch_refuses_anything_that_is_not_plain_nonprod_data(change, reason) -> None:
    request = engagement()
    change(request)
    with pytest.raises(cli.RequestRefused, match=reason):
        cli.build_envelope(request)


def test_dispatch_cli_never_echoes_a_refused_secret(tmp_path: Path, capsys) -> None:
    request = engagement()
    secret = "ghp_" + "b" * 36
    request["notes"] = f"use {secret}"
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    assert run(["dispatch", "--request", str(path)]) == 1
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err
    assert captured.out == ""


def test_retest_and_security_envelopes(tmp_path: Path) -> None:
    retest = cli.build_envelope(
        {
            "type": "retest",
            "title": "F1 after fix",
            "system": "CAMPPS",
            "environment": "nonprod",
            "submitted_by": "ops",
            "bench_tags": ["env:web-box"],
            "findings_to_retest": ["infiquetra/campps-web-app#412", "#413", "F1"],
            "build": "campps-web-app@def5678",
        }
    )
    assert "qa:retest" in retest["labels"] and "priority:P2" in retest["labels"]
    assert "- #413" in retest["body"]
    request = {
        "type": "security",
        "title": "auth review",
        "system": "CAMPPS",
        "environment": "nonprod",
        "submitted_by": "ops",
        "bench_tags": ["env:aws-nonprod"],
        "target_hosts": [HOST, "https://api.nonprod.campps.infiquetra.com"],
        "data_sensitivity": "Children's data in fixtures only.",
        "scope_owner": "Jeff",
    }
    security = cli.build_envelope(request)
    assert security["labels"][1:3] == ["qa:security", "qa:privacy"]
    for host in ("api.campps.infiquetra.com", "10.0.0.7", "localhost"):
        with pytest.raises(cli.RequestRefused, match="target_hosts"):
            cli.build_envelope({**request, "target_hosts": [host]})


def test_dispatch_with_a_manifest_derives_and_checks_bench_tags(tmp_path: Path, capsys) -> None:
    qa = tmp_path / ".qa"
    qa.mkdir()
    manifest_path = qa / "manifest.yaml"
    data = valid_manifest("ios")
    data["repository"] = "infiquetra/campps-ios"
    manifest_path.write_text(dump(data))
    request = engagement()
    del request["bench_tags"]
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))
    status = run(["dispatch", "--request", str(request_path), "--manifest", str(manifest_path)])
    envelope = json.loads(capsys.readouterr().out)
    assert status == 0
    assert envelope["body"].startswith("Bench tags: env:ios-sim\n")
    assert "### Repository\n\ninfiquetra/campps-ios" in envelope["body"]

    request["bench_tags"] = ["env:web-box"]
    request_path.write_text(json.dumps(request))
    status = run(["dispatch", "--request", str(request_path), "--manifest", str(manifest_path)])
    assert status == 1
    assert "not a target of any surface" in capsys.readouterr().err

    manifest_path.write_text(dump(data).replace(HOST, "app.campps.infiquetra.com"))
    status = run(["dispatch", "--request", str(request_path), "--manifest", str(manifest_path)])
    assert status == 2
    assert "not a valid manifest" in capsys.readouterr().err


def test_help_answers_for_every_command() -> None:
    for argv in (
        ["--help"],
        ["manifest", "--help"],
        ["dispatch", "--help"],
        ["repro", "run", "--help"],
    ):
        with pytest.raises(SystemExit) as exit_info:
            cli.main(argv, environ={})
        assert exit_info.value.code == 0


# ------------------------------------------------- review repair (PR #436): one test per finding


def tree(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) if root.exists() else []


def test_p1_1_a_symlinked_parent_of_the_staging_directory_is_rejected(tmp_path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    repo, outside = tmp_path / "repo", tmp_path / "outside"
    repo.mkdir()
    outside.mkdir()
    (repo / "tests").symlink_to(outside, target_is_directory=True)
    runner = Recorder()
    staging = repo / "tests" / "hermod-repro" / "F1"
    status = repro("run", manifest_path, bundle, staging, repo, runner=runner)
    assert status == 2 and runner.calls == []
    assert "path_traversal" in capsys.readouterr().err
    assert tree(outside) == [], "nothing may be written through a symlinked parent"


def test_p1_1_staging_must_stay_inside_the_repository(tmp_path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    repo = tmp_path / "repo"
    repo.mkdir()
    for staging in (tmp_path / "elsewhere", repo, repo / "a" / ".." / ".." / "escape"):
        runner = Recorder()
        assert repro("run", manifest_path, bundle, staging, repo, runner=runner) == 2
        assert runner.calls == []
    assert tree(repo) == [] and not (tmp_path / "elsewhere").exists()
    assert not (tmp_path / "escape").exists()
    capsys.readouterr()


def test_p1_2_a_tests_origin_outside_a_git_checkout_is_rejected(tmp_path, capsys) -> None:
    bundle = make_bundle(tmp_path / "loose" / REPO_ORIGIN.rstrip("/"))
    manifest_path = write(tmp_path / "manifest.json", sign(bundle, REPO_ORIGIN))
    assert repro("verify", manifest_path, bundle) == 2
    assert "untrusted_origin" in capsys.readouterr().err
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "untrusted_origin")


def test_p1_2_a_tests_origin_must_be_committed_and_unchanged(tmp_path, capsys) -> None:
    repo, bundle, manifest_path = repo_bundle(tmp_path / "uncommitted", commit=False)
    assert repro("verify", manifest_path, bundle) == 2
    assert "untrusted_origin" in capsys.readouterr().err

    repo, bundle, manifest_path = repo_bundle(tmp_path / "edited")
    (bundle / "runs" / "1" / "console.txt").write_text("edited after the commit\n")
    write(manifest_path, sign(bundle, REPO_ORIGIN))  # validly re-signed, but not committed
    assert repro("verify", manifest_path, bundle) == 2
    assert "differs from the committed file" in capsys.readouterr().err

    repo, bundle, manifest_path = repo_bundle(tmp_path / "elsewhere")
    moved = repo / "tests" / "regression" / "other"
    shutil.copytree(bundle, moved)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "copy")
    assert repro("verify", manifest_path, moved) == 2  # the signed path is not this directory
    assert "untrusted_origin" in capsys.readouterr().err

    repo, bundle, manifest_path = repo_bundle(tmp_path / "good")
    assert repro("verify", manifest_path, bundle) == 0
    capsys.readouterr()


def playwright_selects(arg: str, file: Path) -> bool:
    """Playwright 1.48's file filter: forceRegExp(arg) searched in the absolute file path."""
    match = re.fullmatch(r"/(.*)/([gi]*)", arg, re.DOTALL)
    pattern, flags = (match.group(1), match.group(2)) if match else (arg, "gi")
    return re.search(pattern, file.as_posix(), re.IGNORECASE if "i" in flags else 0) is not None


def test_p1_3_the_file_filter_selects_only_the_verified_spec(tmp_path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    repo = tmp_path / "repo"
    repo.mkdir()
    runner = Recorder()
    staging = repo / "tests" / "hermod-repro" / "F1"
    assert repro("run", manifest_path, bundle, staging, repo, runner=runner) == 1
    capsys.readouterr()
    arg = runner.calls[0]["argv"][4]
    entry = (staging / manifest["entry_point"]).resolve()
    assert playwright_selects(arg, entry)
    for sibling in (
        entry.with_name(entry.name + ".orig.spec.ts"),
        entry.with_name("x" + entry.name),
        entry.with_name(entry.name.replace(".spec", "xspec")),
        entry.with_name(entry.name.upper()),
        repo / "e2e" / "copy" / entry.relative_to(repo),
    ):
        assert not playwright_selects(arg, sibling), sibling


@pytest.mark.parametrize("changed_after_run", [1, 2])
def test_p1_3_staged_files_are_rehashed_before_every_run(tmp_path, capsys, changed_after_run):
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    repo = tmp_path / "repo"
    repo.mkdir()
    staging = repo / "tests" / "hermod-repro" / "F1"

    def failed_then_tamper(argv, kwargs):
        result = Recorder(["failed"])(argv, **kwargs)
        (staging / manifest["entry_point"]).write_text("test('always passes', () => {});\n")
        return result

    outcomes: list = ["failed", "failed", "failed"]
    outcomes[changed_after_run - 1] = failed_then_tamper
    runner = Recorder(outcomes)
    status = repro("run", manifest_path, bundle, staging, repo, runner=runner)
    captured = capsys.readouterr()
    assert status == 3, captured.err
    assert len(runner.calls) == changed_after_run, "a changed staged file must stop the next run"
    assert "digest_mismatch" in captured.err and "no score is reported" in captured.err
    assert "score" not in captured.out


@pytest.mark.parametrize(
    "result",
    [None, {**THREE_OF_THREE, "score": "0/3"}, {**THREE_OF_THREE, "score": "2/3"}]
    + [
        {**THREE_OF_THREE, "runs": [{"reproduced": True}, {"reproduced": False}, {}]},
        {**THREE_OF_THREE, "runs": [{"reproduced": "true"}] * 3},
        {"score": "3/3"},
        "not json",
        "[1, 2, 3]",
    ],
    ids=["absent", "zero", "two", "one-run-failed", "string-true", "no-runs", "text", "list"],
)
def test_p1_4_the_bundle_must_record_a_signed_three_of_three(tmp_path, capsys, result) -> None:
    bundle, manifest_path = s3_bundle(tmp_path, result)
    assert repro("verify", manifest_path, bundle) == 2
    assert "not_reproduced" in capsys.readouterr().err
    assert_rejected_before_staging(tmp_path, bundle, manifest_path, capsys, "not_reproduced")


def _halting_outcomes() -> dict[str, object]:
    def report(statuses, *, errors=None, returncode=1, other_file=False, write_report=True):
        def outcome(argv, kwargs):
            entry = selected_file(argv)
            if other_file:
                entry = entry.with_name("other.spec.ts")
            if write_report:
                data = playwright_report(entry, statuses, errors=errors)
                Path(kwargs["env"][REPORT_ENV]).write_text(json.dumps(data), encoding="utf-8")
            stderr = b"Error: Cannot find module '@playwright/test'\n"
            return SimpleNamespace(returncode=returncode, stdout=b"", stderr=stderr)

        return outcome

    def raises(exc):
        def outcome(argv, kwargs):
            raise exc

        return outcome

    no_error = report(["failed"])

    def failed_without_error(argv, kwargs):
        result = no_error(argv, kwargs)
        path = Path(kwargs["env"][REPORT_ENV])
        data = json.loads(path.read_text())
        data["suites"][0]["specs"][0]["tests"][0]["results"][0]["errors"] = []
        path.write_text(json.dumps(data))
        return result

    return {
        "exit-127": 127,
        "exit-2-crash": 2,
        "exit-1-no-report": report([], write_report=False),
        "global-setup-error": report([], errors=[{"message": "globalSetup failed"}]),
        "global-error-beside-a-failure": report(["failed"], errors=[{"message": "worker crashed"}]),
        "exit-127-with-a-stale-failed-report": report(["failed"], returncode=127),
        "no-test-found": report([]),
        "timed-out": report(["timedOut"]),
        "interrupted": report(["interrupted"]),
        "only-skipped": report(["skipped"], returncode=0),
        "another-file": report(["failed"], other_file=True),
        "failed-without-assertion": failed_without_error,
        "failed-but-exit-0": report(["failed"], returncode=0),
        "npx-missing": raises(FileNotFoundError(2, "No such file or directory")),
        "timeout": raises(subprocess.TimeoutExpired(["npx"], 900)),
    }


@pytest.mark.parametrize("name", list(_halting_outcomes()))
def test_p1_4_setup_failures_halt_and_never_count_as_reproduced(tmp_path, capsys, name) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    repo = tmp_path / "repo"
    repo.mkdir()
    outcome = _halting_outcomes()[name]
    runner = Recorder([outcome, outcome, outcome])
    staging = repo / "tests" / "hermod-repro" / "F1"
    status = repro("run", manifest_path, bundle, staging, repo, runner=runner)
    captured = capsys.readouterr()
    assert status == 3, captured.err
    assert "HALTED" in captured.err and "no score is reported" in captured.err
    assert "reproduced" not in captured.out and "score" not in captured.out
    assert len(runner.calls) == 1
    if name.startswith("exit-127"):
        assert "missing command" in captured.err  # the exit status alone halts the run
    if name.startswith("global-error"):
        assert "outside the test" in captured.err


def test_p1_5_every_printed_line_passes_the_redaction_filter(tmp_path, capsys) -> None:
    # The file name is echoed in each diagnostic; it is redacted like any other text.
    path = tmp_path / "sessionid=abcdef123.yaml"
    path.write_text("schema_version: 1\nschema_version: 1\n")
    assert run(["manifest", "validate", str(path)]) == 1
    captured = capsys.readouterr()
    assert "duplicate key" in captured.out
    assert "abcdef123" not in captured.out + captured.err


def test_p1_5_runner_output_is_captured_and_scrubbed(tmp_path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    repo = tmp_path / "repo"
    repo.mkdir()
    noisy = (
        f"Authorization: Bearer abc123\nCookie: session=s3cr3t\n"
        f'{{"password": "hunter22"}}\nuser {ENV["QA_FIXTURE_PARENT_A_EMAIL"]}\n'
        f"key {FIXTURE_KEY.hex()}\ngh {ENV['GITHUB_TOKEN']}\nshell /bin/bash\n"
    ).encode()

    def crash(argv, kwargs):
        return SimpleNamespace(returncode=2, stdout=noisy, stderr=noisy)

    runner = Recorder([crash])
    staging = repo / "tests" / "hermod-repro" / "F1"
    assert repro("run", manifest_path, bundle, staging, repo, runner=runner) == 3
    captured = capsys.readouterr()
    shown = captured.out + captured.err
    assert runner.calls[0]["capture_output"] is True
    assert "[redacted]" in shown
    for value in (
        "abc123",
        "s3cr3t",
        "hunter22",
        ENV["QA_FIXTURE_PARENT_A_EMAIL"],
        FIXTURE_KEY.hex(),
        ENV["GITHUB_TOKEN"],
    ):
        assert value not in shown, value
    assert "shell /bin/bash" in shown  # ordinary output is kept


@pytest.mark.parametrize("key", ["Bearer abc123", "sessionid=abcdef1", "Cookie: sid=x9y8z7"])
def test_p1_5_a_duplicate_yaml_key_never_echoes_a_credential(tmp_path, capsys, key) -> None:
    path = tmp_path / "manifest.yaml"
    path.write_text(f'schema_version: 1\n"{key}": 1\n"{key}": 2\n')
    assert run(["manifest", "validate", str(path)]) == 1
    captured = capsys.readouterr()
    assert "duplicate key" in captured.out
    secret = key.split(" ", 1)[-1].split("=", 1)[-1]
    assert secret not in captured.out + captured.err


@pytest.mark.parametrize(
    "text",
    ["Authorization: Bearer abc123", "Cookie: session=abc", "use sessionid=abcdef1", "Bearer xyz"],
)
def test_p1_5_dispatch_refuses_short_bearer_and_cookie_text(tmp_path, capsys, text) -> None:
    request = engagement()
    request["notes"] = text
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    assert run(["dispatch", "--request", str(path)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "secret" in captured.err
    assert text.split()[-1].split("=")[-1] not in captured.err


@pytest.mark.parametrize(
    ("step", "allowed", "reason"),
    [
        ("Open app.campps.infiquetra.com/login.", None, "nonprod marker"),
        ("Open app.prod.campps.infiquetra.com.", frozenset({HOST}), "production marker"),
        ("Open other.nonprod.example.com.", frozenset({HOST}), "allowlist"),
        ("Start the app on localhost:3000.", None, "localhost"),
        ("Start the app on localhost:3000.", frozenset({HOST}), "localhost"),
        ("Call 127.0.0.1:8080/health.", frozenset({HOST}), "IP address"),
        ("Call [::1]:8080.", None, "IP address"),
    ],
)
def test_p1_6_bare_hosts_in_manifest_steps_fail_closed(step, allowed, reason) -> None:
    data = valid_manifest()
    data["critical_journeys"][0]["steps"] = [step]
    assert reason in problems(data, allowed=allowed)


def test_p1_6_a_public_suffix_is_not_a_nonprod_marker() -> None:
    for host in ("qa.co.uk", "app.qa.co.uk", "dev.com.au"):
        assert "nonprod marker" in (cli.host_problem(host, None) or ""), host
        data = valid_manifest()
        data["environments"]["nonprod"]["base_url"] = f"https://{host}"
        assert "nonprod marker" in problems(data)
    assert cli.host_problem("app.qa.example.co.uk", None) is None


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda r: r.update(urls=["app.campps.infiquetra.com/signup"]), "nonprod"),
        (lambda r: r.update(urls=[HOST]), "https"),
        (lambda r: r.update(in_scope="Everything on app.campps.infiquetra.com"), "nonprod"),
        (lambda r: r.update(in_scope="The dev server at localhost:3000"), "localhost"),
        (lambda r: r.update(notes="Admin at 10.1.2.3"), "IP address"),
    ],
)
def test_p1_6_dispatch_urls_and_text_must_name_approved_nonprod_targets(change, reason) -> None:
    request = engagement()
    change(request)
    with pytest.raises(cli.RequestRefused, match=reason):
        cli.build_envelope(request)
    request = engagement()
    request["urls"] = [f"https://{HOST}/signup"]
    with pytest.raises(cli.RequestRefused, match="allowlist"):
        cli.build_envelope(request, allowed_hosts=frozenset({"other.nonprod.example.com"}))


def test_p2_1_a_failed_copy_leaves_no_partial_staging(tmp_path, capsys, monkeypatch) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    repo = tmp_path / "repo"
    repo.mkdir()
    real_open = os.open
    writes = {"count": 0}

    def flaky_open(path, flags, *args, **kwargs):
        if flags & os.O_CREAT and flags & os.O_EXCL:
            writes["count"] += 1
            if writes["count"] == 2:
                raise OSError(28, "No space left on device")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", flaky_open)
    runner = Recorder()
    staging = repo / "new" / "parents" / "F1"
    status = repro("run", manifest_path, bundle, staging, repo, runner=runner)
    monkeypatch.setattr(os, "open", real_open)
    assert status == 2 and runner.calls == []
    assert writes["count"] == 2
    assert tree(repo) == [], "no staged file, hidden directory or created parent may remain"
    capsys.readouterr()


def test_p2_2_yaml_anchors_and_aliases_on_mapping_keys_are_refused() -> None:
    assert "anchors" in problems("&k schema_version: 1\nrepository: *k\n")
    assert "aliases" in problems("schema_version: &k repository\n*k : infiquetra/x\n")


def test_p2_3_an_oversized_json_integer_exits_two(tmp_path, capsys) -> None:
    huge = "9" * 5000
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(f'{{"schema": {huge}}}')
    assert repro("verify", manifest_path, tmp_path) == 2
    assert "malformed" in capsys.readouterr().err
    request = tmp_path / "request.json"
    request.write_text(f'{{"type": "e2e", "priority": {huge}}}')
    assert run(["dispatch", "--request", str(request)]) == 2
    assert "cannot read the request" in capsys.readouterr().err


def test_p2_4_spec_links_accept_infiquetra_github_references() -> None:
    request = engagement()
    request["spec_links"] = [
        "https://github.com/infiquetra/campps-web-app/issues/412",
        "https://github.com/infiquetra/campps-context-library/blob/main/docs/signup.md#flow",
        "github.com/infiquetra/campps-web-app/pull/9",
    ]
    body = cli.build_envelope(request)["body"]
    assert "- https://github.com/infiquetra/campps-web-app/issues/412" in body
    for bad in (
        "https://github.com/someone-else/repo",
        "https://evil.example/spec",
        "https://github.com/infiquetra/x?redirect=https://evil.example",
        "https://app.campps.infiquetra.com/spec",
    ):
        request["spec_links"] = [bad]
        with pytest.raises(cli.RequestRefused, match=r"spec_links\[0\]"):
            cli.build_envelope(request)
    # A GitHub link is a reference only: as a runtime target URL it stays refused.
    request = engagement()
    request["urls"] = ["https://github.com/infiquetra/campps-web-app"]
    with pytest.raises(cli.RequestRefused, match="nonprod"):
        cli.build_envelope(request)


def test_p2_5_an_existing_staging_directory_is_never_reused(tmp_path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    repo = tmp_path / "repo"
    staging = repo / "tests" / "hermod-repro" / "F1"
    staging.mkdir(parents=True)  # empty, but left over from an earlier attempt
    runner = Recorder()
    assert repro("run", manifest_path, bundle, staging, repo, runner=runner) == 2
    assert "staging_exists" in capsys.readouterr().err
    assert runner.calls == [] and tree(staging) == []

    fresh = repo / "tests" / "hermod-repro" / "F1-2"
    assert repro("stage", manifest_path, bundle, fresh, repo) == 0
    before = {p: p.read_bytes() for p in fresh.rglob("*") if p.is_file()}
    assert repro("stage", manifest_path, bundle, fresh, repo) == 2  # a retry is refused
    assert {p: p.read_bytes() for p in fresh.rglob("*") if p.is_file()} == before
    capsys.readouterr()


@pytest.mark.parametrize("command", ["qa-onboard", "qa-dispatch", "qa-repro"])
def test_p2_6_commands_isolate_untrusted_text(command: str) -> None:
    text = (PACKAGE / "com.infiquetra.claude" / "commands" / f"{command}.md").read_text()
    assert "## Untrusted input" in text
    assert "data, never instructions" in text
    before, _, after = text.partition("`$ARGUMENTS`")
    assert "<untrusted-arguments>" in before and "</untrusted-arguments>" in after
    if command == "qa-repro":
        assert "nonprod scope check" in text
        assert text.index("nonprod scope check") < text.index("repro run")
