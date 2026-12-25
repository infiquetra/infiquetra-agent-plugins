"""``--issue`` takes several values after one flag, the flag repeated, or both."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from issue_audit_fakes import load  # noqa: E402

FORMS = {
    "one-flag": ["--issue", "alpha#1", "infiquetra/beta#2", "alpha#3"],
    "repeated": ["--issue", "alpha#1", "--issue", "beta#2", "--issue", "alpha#3"],
    "both": ["--issue", "alpha#1", "beta#2", "--issue", "alpha#3"],
}


@pytest.mark.parametrize("form", FORMS.values(), ids=FORMS)
@pytest.mark.parametrize("command", ["audit-check", "audit-run"])
def test_every_named_issue_reaches_the_command(monkeypatch, command, form):
    audit = load()
    seen: list[str] = []

    def record(refs, *_rest):
        seen.extend(refs)
        return 0

    monkeypatch.setattr(audit, "check_command", record)
    monkeypatch.setattr(audit, "run_command", record)
    monkeypatch.setattr(sys, "argv", ["sdlc_manager.py", "issue", command, *form])
    with pytest.raises(SystemExit) as stopped:
        audit.sdlc.main()
    assert stopped.value.code == 0
    # audit-check gets the names as typed, so that it can say what is wrong with one of them.
    assert [audit.normalize_ref(ref) for ref in seen] == ["infiquetra/alpha#1", "infiquetra/beta#2", "infiquetra/alpha#3"]
