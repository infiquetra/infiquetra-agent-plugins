"""Contract tests for scripts/hermod_qa_cli.py.

Every test is offline: an autouse fixture makes any socket connection fail the test. The repro
tests replace the Playwright runner with a recorder, so no script ever executes.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import socket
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


class Recorder:
    """Stands in for subprocess.run; counts calls and returns a chosen exit status."""

    def __init__(self, returncodes: list[int] | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.returncodes = returncodes or [1, 1, 1]

    def __call__(self, argv: list[str], **kwargs: object) -> SimpleNamespace:
        self.calls.append({"argv": argv, **kwargs})
        return SimpleNamespace(returncode=self.returncodes[len(self.calls) - 1])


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


def test_signed_round_trip_stages_and_runs_three_times(tmp_path: Path, capsys) -> None:
    bundle = tmp_path / "bundle"
    (bundle / "repro").mkdir(parents=True)
    (bundle / "repro" / "F9.spec.ts").write_text("test('F9', async () => {});\n")
    (bundle / "runs" / "1").mkdir(parents=True)
    (bundle / "runs" / "1" / "console.txt").write_text("expected heading missing\n")
    key = cli.SigningKey(FIXTURE_KEY_ID, FIXTURE_KEY)
    manifest = cli.build_signed_manifest(
        bundle,
        "repro/F9.spec.ts",
        "tests/regression/hermod/F9/",
        key,
        build="b",
        persona="p",
        model="m",
        run_label="elli-r2",
        captured_at="2026-12-15T00:00:00+00:00",
    )
    manifest_path = write(tmp_path / "manifest.json", manifest)
    staging = tmp_path / "staging"

    assert run(["repro", "verify", str(manifest_path), "--bundle", str(bundle)]) == 0
    runner = Recorder([1, 1, 1])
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
    out = capsys.readouterr().out
    assert status == 1  # the defect reproduced: the fail-first state
    assert "score 3/3 reproduced" in out
    for path in ("repro/F9.spec.ts", "runs/1/console.txt"):
        assert (staging / path).read_bytes() == (bundle / path).read_bytes()
    assert len(runner.calls) == 3
    call = runner.calls[0]
    assert call["argv"][:4] == ["npx", "--no-install", "playwright", "test"]
    assert call["argv"][4] == str((staging / "repro" / "F9.spec.ts").resolve())
    assert call["cwd"] == str(tmp_path)
    env = call["env"]
    assert "HERMOD_REPRO_SIGNING_KEY" not in env and "GITHUB_TOKEN" not in env
    assert env["QA_FIXTURE_PARENT_A_EMAIL"] == ENV["QA_FIXTURE_PARENT_A_EMAIL"]

    fixed = tmp_path / "staging-after-fix"
    status = run(
        [
            "repro",
            "run",
            str(manifest_path),
            "--bundle",
            str(bundle),
            "--into",
            str(fixed),
            "--cwd",
            str(tmp_path),
        ],
        runner=Recorder([0, 0, 0]),
    )
    assert status == 0
    assert "score 0/3 reproduced" in capsys.readouterr().out


def test_stage_prints_the_fail_first_command(tmp_path: Path, capsys) -> None:
    bundle, manifest_path, manifest = copy_fixture(tmp_path)
    write(manifest_path, manifest)
    staging = tmp_path / "staging"
    status = run(
        ["repro", "stage", str(manifest_path), "--bundle", str(bundle), "--into", str(staging)]
    )
    out = capsys.readouterr().out
    assert status == 0
    assert "STAGED: 2 verified files" in out
    assert "fail-first: npx --no-install playwright test" in out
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
    status = run(
        ["repro", "run", str(manifest_path), "--bundle", str(bundle), "--into", str(staging)],
        env=env,
        runner=runner,
    )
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
        status = run(
            ["repro", "run", str(manifest_path), "--bundle", str(bundle), "--into", str(staging)],
            runner=runner,
        )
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
