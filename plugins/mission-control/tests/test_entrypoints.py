"""Credential-free entrypoint probes for the authored mission-control package.

tests/test_client_entrypoints.py skips a package that has no PROVENANCE.json.
This module runs the same probe for the scripts the port descriptor names.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1]
ENTRYPOINTS = (
    "scripts/sdlc_manager.py",
    "scripts/board_census.py",
    "scripts/check_pagination.py",
    "scripts/executor_profile_lint.py",
    "scripts/sync_template_docs.py",
)


@pytest.mark.parametrize("relative", ENTRYPOINTS)
def test_entrypoint_help_exits_zero_without_github_credentials(relative: str) -> None:
    script = PACKAGE / relative
    assert script.is_file()
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GH_", "GITHUB_"))
    }
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
        env=environment,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    combined = (completed.stdout + completed.stderr).lower()
    assert "usage:" in combined or "pagination lint passed" in combined


@pytest.mark.parametrize(
    ("repo", "board_key", "display_name", "project_number"),
    [
        ("galdris", "galdris", "Galdris", 25),
        ("ai-research-lab", "cognitive-ai-research", "AI Research Lab", 17),
        ("team-hermod", "quality-assurance", "Quality Assurance", 26),
    ],
)
def test_board_discovery_uses_the_vendored_registry(
    tmp_path: Path, repo: str, board_key: str, display_name: str, project_number: int
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    # Satisfy ancillary reads locally, leaving the registry on its vendored fallback.
    for name in ("labels.json", "beads-config.json"):
        (config_dir / name).write_text("{}", encoding="utf-8")
    env = {
        **os.environ,
        "INFIQUETRA_SDLC_PATH": str(tmp_path),
        "PATH": str(tmp_path),
    }
    command = [sys.executable, str(PACKAGE / "scripts/sdlc_manager.py"), "--format", "json"]

    def run(*args: str) -> object:
        completed = subprocess.run(
            [*command, *args], capture_output=True, text=True, env=env, timeout=10, check=False
        )
        assert completed.returncode == 0, completed.stderr
        return json.loads(completed.stdout)

    config = run("config", "show")
    assert isinstance(config, dict)
    projects = config["project_mappings"]["projects"]
    assert {board["number"] for board in projects.values()} == {4, *range(10, 27)}
    assert projects[board_key]["name"] == display_name
    assert run("flow", "discover-project", "--repo", repo) == [
        {"name": display_name, "number": project_number},
    ]
