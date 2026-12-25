"""The containment proof against the Claude Code installed here. No model is used.

``issue_audit.claude_shell`` runs the real ``claude`` with the reviewer's own options and a local
server in the model's place, so these tests need no account and cost nothing.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from issue_audit_fakes import SCRIPTS, load  # noqa: E402

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or not shutil.which("claude"), reason="needs Claude Code on a Mac"
)

# The same start as the proof's own, with one setting changed first.
_OPENED = """
import sys, pathlib
sys.path.insert(0, {scripts!r})
import issue_audit
real = issue_audit.claude_settings
def opened(folder):
    settings = real(folder)
    files, network = settings["sandbox"]["filesystem"], settings["sandbox"]["network"]
    {change}
    return settings
issue_audit.claude_settings = opened
print(issue_audit.claude_shell(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3:]))
"""


@pytest.fixture
def run():
    root = Path(tempfile.mkdtemp(prefix="issue-audit-test-")).resolve()
    folder = root / "review"
    folder.mkdir()
    schema = root / "schema.json"
    schema.write_text(json.dumps(load()._answer_schema(["infiquetra/alpha#1"])), encoding="utf-8")
    yield folder, schema
    shutil.rmtree(root, ignore_errors=True)


def test_the_installed_claude_passes_the_proof(run):
    audit = load()
    assert audit.prove_contained(audit._claude_sandbox(*run), run[0]) is None


@pytest.mark.parametrize(
    ("change", "found"),
    [
        ('files["denyWrite"] = []; files["allowWrite"] = [str(folder)]', "a write inside"),
        ('files["denyRead"] = []', "a read outside"),
        ('network["allowedDomains"] = ["127.0.0.1"]', "a network connection"),
        ('settings["sandbox"] = {"enabled": False}', "a read outside"),
    ],
    ids=["writes", "reads", "network", "no-sandbox"],
)
def test_one_opened_setting_makes_the_proof_fail(run, change, found):
    audit = load()
    folder, schema = run
    script = _OPENED.format(scripts=str(SCRIPTS), change=change)

    def builder(probe):
        return [sys.executable, "-B", "-c", script, str(folder), str(schema), *probe]

    with pytest.raises(audit.ReviewerNotContained, match=f"{found}.*succeeded"):
        audit.prove_contained(builder, folder)
