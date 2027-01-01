#!/usr/bin/env python3
"""
Infiquetra SDLC Manager — Unified CLI for Infiquetra SDLC automation.

Reads configuration dynamically from the infiquetra-sdlc repository checkout
(INFIQUETRA_SDLC_PATH env var, default: ~/workspace/infiquetra/infiquetra-sdlc).

All GitHub operations use the `gh` CLI for zero-token-management auth.

Active boards: Operations, Asgard, CAMPPS. Board/metrics commands require an
explicit --project (KTD17); there is no default board.

Usage:
    sdlc_manager.py board view --project operations
    sdlc_manager.py board add --project asgard --repo athena-service --number 42
    sdlc_manager.py board move --project asgard --repo athena-service --number 42 --status "Active"
    sdlc_manager.py board archive --project asgard [--dry-run]
    sdlc_manager.py board wip --project asgard
    sdlc_manager.py board standup --project operations
    sdlc_manager.py board discover-fields --project operations

    sdlc_manager.py issue create --repo athena-service --type capability
    sdlc_manager.py issue prepare --repo athena-service --type capability --team asgard \
      --project asgard --from docs/plans/example.md
    sdlc_manager.py issue create-prepared docs/sdlc-issue-drafts/<draft>.md
    sdlc_manager.py issue intent-envelope --run-mode unattended --merge auto

    sdlc_manager.py [--format json] issue audit-check --issue athena-service#42 [repo#N ...]
    sdlc_manager.py issue audit-run --issue athena-service#42 [repo#N ...] [--dry-run]
    sdlc_manager.py issue audit-list [--since 2026-12-01]

    sdlc_manager.py labels sync-fields --repo athena-service --number 42
    sdlc_manager.py labels audit --repo athena-service
    sdlc_manager.py labels deploy --repo athena-service
    sdlc_manager.py labels auto-label --repo athena-service --number 42
    sdlc_manager.py fields create-option --project asgard --field initiative --option "new-initiative"
    sdlc_manager.py fields set-options --project asgard --field Status --options-file options.json
    sdlc_manager.py fields discover --project asgard
    # fields create-option ONLY inspects a field and prints its options — it
    # performs no mutation; writes go through fields set-options (complete
    # option list, existing ids preserved)

    sdlc_manager.py metrics cycle-time --project asgard [--days 30] [--type capability]
    sdlc_manager.py metrics throughput --project asgard [--weeks 4]
    sdlc_manager.py metrics wip-age --project asgard
    sdlc_manager.py metrics column-time --project asgard --number 42

    sdlc_manager.py milestones create --repo athena-service --title "Pilot: Auth MVP" --due-date 2026-04-15
    sdlc_manager.py milestones list --repo athena-service [--state open]
    sdlc_manager.py milestones progress --repo athena-service --milestone 1
    sdlc_manager.py milestones link --repo athena-service --issue 42 --milestone 1

    sdlc_manager.py rollout status [--team asgard]
    sdlc_manager.py rollout gap-analysis --repo athena-service
    sdlc_manager.py rollout deploy-labels --repo athena-service
    sdlc_manager.py rollout deploy-templates --repo athena-service
    sdlc_manager.py rollout deploy-all --repo athena-service

    sdlc_manager.py flow set-field --project asgard --repo R --number N --field Initiative --option <name>
    sdlc_manager.py flow field-options --project asgard --field Objective
    sdlc_manager.py flow discover-project --repo athena-service
    sdlc_manager.py flow link-sub-issue --parent-repo R --parent-number P --child-repo R2 --child-number C
    sdlc_manager.py flow unlink-sub-issue --parent-repo R --parent-number P --child-repo R2 --child-number C
    sdlc_manager.py flow verify-label --repo athena-service --name high-priority [--color D93F0B] [--description "..."]
    sdlc_manager.py flow validate-card --repo athena-service --number 42

    sdlc_manager.py config show

Environment Variables:
    INFIQUETRA_SDLC_PATH: Path to infiquetra-sdlc repo (default: ~/workspace/infiquetra/infiquetra-sdlc)
"""

import argparse
import base64
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

# This script's own directory, so the sibling modules beside it import whether
# the file is run by path, imported by a test that inserted this directory, or
# loaded from an installed plugin tree.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import triage_suggest  # noqa: E402 - must follow the sys.path line above
import audit_cards  # noqa: E402
import qa_directive  # noqa: E402

# ===========================
# CONFIGURATION
# ===========================

ORG = "infiquetra"
MAX_GITHUB_LABEL_DESCRIPTION_LENGTH = 100
MIMIR_COVERAGE_REPO = "team-mimir"
MIMIR_COVERAGE_PATH = "deploy/repository_coverage.yml"
MIMIR_INTAKE_LABEL = "intake:mimir"
MIMIR_AUTHORIZED_ROLES = frozenset({"triage", "write", "maintain", "admin"})


def _normalize_repo_arg(value: str) -> str:
    """Normalize a CLI repo argument to the script's internal bare-name contract."""
    repo = value.strip()
    if not repo:
        raise argparse.ArgumentTypeError("repo cannot be empty")
    if "/" not in repo:
        return repo
    owner, name = repo.split("/", 1)
    if not owner or not name or "/" in name:
        raise argparse.ArgumentTypeError("repo must be a bare repository name or infiquetra/<repo>")
    if owner.lower() != ORG.lower():
        raise argparse.ArgumentTypeError(
            f"unsupported repo owner {owner!r}; pass a bare Infiquetra repo name or {ORG}/<repo>"
        )
    return name


def _issue_ref_arg(value: str) -> str:
    """Normalize ``repo#n`` or ``infiquetra/repo#n`` to ``infiquetra/repo#n``, in lower case like GitHub."""
    repo, _, number = value.strip().lower().partition("#")
    if not re.fullmatch(r"[1-9][0-9]*", number):
        raise argparse.ArgumentTypeError(f"{value!r} is not repo#number")
    return f"{ORG}/{_normalize_repo_arg(repo)}#{number}"


def _date_arg(value: str) -> str:
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a YYYY-MM-DD date") from None


def _parse_numbers_arg(value: str) -> list[int]:
    """Parse a comma-separated issue-number list for CLI batch commands."""
    numbers: list[int] = []
    for part in value.split(","):
        raw = part.strip()
        if not raw:
            raise argparse.ArgumentTypeError("numbers must be comma-separated issue numbers")
        try:
            number = int(raw)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"invalid issue number {raw!r}") from exc
        if number <= 0:
            raise argparse.ArgumentTypeError("issue numbers must be positive integers")
        numbers.append(number)
    if not numbers:
        raise argparse.ArgumentTypeError("numbers cannot be empty")
    return numbers


def get_sdlc_path() -> Path:
    """Get path to infiquetra-sdlc checkout."""
    env_path = os.environ.get("INFIQUETRA_SDLC_PATH")
    if env_path:
        return Path(env_path).expanduser()
    return Path.home() / "workspace" / "infiquetra" / "infiquetra-sdlc"


# ===========================
# PER-USER DEFAULTS
# ===========================
# Sticky defaults persisted at ~/.claude/sdlc-defaults.json. The first-run
# wizard (`config init-defaults`) seeds the file. Subsequent commands read
# defaults from here and present them as prompt-default values; operators
# override per-card by typing a different value at the prompt.

_USER_DEFAULTS_PATH = Path.home() / ".claude" / "sdlc-defaults.json"

# Schema (all keys optional; missing keys = no default for that prompt).
# Listed here so callers and the wizard agree on the set:
_USER_DEFAULTS_KEYS = (
    "assignee",  # gh login (NOT OS $USER) — fetched via `gh api user --jq .login`
    "default_project",  # e.g., "operations"
    "default_status",  # e.g., "Backlog"
    "default_priority",  # e.g., "medium-priority"
    "default_initiative",  # option name on Olympus board (None until field is created)
    "default_objective",  # option name on Olympus board (None until field is created)
    "preferred_repos",  # list[str] of repos the operator works with most
)


def load_user_defaults() -> dict[str, Any]:
    """Read ~/.claude/sdlc-defaults.json. Returns {} on:
      - file missing (first run)
      - malformed JSON (warn + return {})
      - non-object root (warn + return {})
      - unreadable file / encoding errors (warn + return {})

    The CLI must remain usable even if the defaults file is corrupt —
    the operator can always re-run `config init-defaults` to reseed it."""
    if not _USER_DEFAULTS_PATH.exists():
        return {}
    try:
        with open(_USER_DEFAULTS_PATH) as f:
            data = json.load(f)
        if not isinstance(data, dict):
            _warn(f"User defaults at {_USER_DEFAULTS_PATH} is not a JSON object; ignoring.")
            return {}
        return data
    except json.JSONDecodeError as e:
        _warn(f"User defaults at {_USER_DEFAULTS_PATH} is malformed JSON ({e}); ignoring.")
        return {}
    except (OSError, UnicodeDecodeError) as e:
        # Permissions, broken symlink, non-UTF-8 encoding, etc. The defaults
        # file is operator-owned and not load-bearing; warn + degrade.
        _warn(
            f"User defaults at {_USER_DEFAULTS_PATH} could not be read "
            f"({type(e).__name__}: {e}); ignoring."
        )
        return {}


def save_user_defaults(data: dict[str, Any]) -> None:
    """Atomically write ~/.claude/sdlc-defaults.json. Creates parent dir
    if missing. Atomic via tempfile + rename so a crash mid-write doesn't
    corrupt the file."""
    _USER_DEFAULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = _USER_DEFAULTS_PATH.with_suffix(".json.tmp")
    with open(tmp_path, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
    tmp_path.replace(_USER_DEFAULTS_PATH)


def get_default(key: str) -> Any:
    """Convenience: read a single default. Returns None if not set."""
    return load_user_defaults().get(key)


def _fetch_gh_login() -> str | None:
    """Get the operator's gh login via `gh api user --jq .login`. Returns
    None if gh is unauthenticated or the call fails — caller decides what
    to do. Importantly, NOT $USER (which can differ from the gh login)."""
    try:
        return _gh(["api", "user", "--jq", ".login"]) or None
    except (GhApiError, RuntimeError):
        return None


def load_config() -> dict[str, Any]:
    """Load SDLC config, preferring live canonical sources when freshness matters."""
    sdlc_path = get_sdlc_path()
    config: dict[str, Any] = {}

    # `legacy_rollout_config` reads `beads-config.json` for back-compat.
    # That file was removed from infiquetra-sdlc on 2026-04-26 (Beads removal);
    # this key now degrades gracefully to {} on missing-file. Several functions
    # below (board_wip, rollout_status, config_show) read this
    # config; they treat empty as "no rollout state tracked" and behave
    # sensibly. When a replacement file ships (e.g., rollout-status.json),
    # rename the key + path here.
    #
    # `project_mappings` resolution order (Phase C foundation):
    #   1. External override:  $INFIQUETRA_SDLC_PATH/config/project-mappings.json
    #   2. Vendored canonical: <plugin>/config/project-mappings.json
    #   3. Remote `gh api` fallback (reads infiquetra-sdlc raw from GitHub)
    # The plugin works without an external infiquetra-sdlc checkout because
    # the vendored copy ships canonical state for the org's projects.
    # Project node IDs captured in the vendored file are best-effort; field
    # and option IDs are NEVER cached (rotate on rename) and are fetched
    # live each call.
    config_files = {
        "labels": sdlc_path / "config" / "labels.json",
        "legacy_rollout_config": sdlc_path / "config" / "beads-config.json",
    }

    for key, path in config_files.items():
        if path.exists():
            with open(path) as f:
                config[key] = json.load(f)
        else:
            # Remote fallback via gh api
            try:
                result = _gh(
                    [
                        "api",
                        f"repos/{ORG}/infiquetra-sdlc/contents/config/{path.name}",
                        "--jq",
                        ".content",
                    ]
                )
                if result:
                    import base64

                    content = base64.b64decode(result.strip()).decode()
                    config[key] = json.loads(content)
            except Exception:
                config[key] = {}

    # Project mappings and SDLC schema each have their own resolution policy.
    # Mappings allow local override for operator workflow testing; schema prefers
    # GitHub main first because a local infiquetra-sdlc checkout may be stale.
    config["project_mappings"] = _resolve_project_mappings(sdlc_path)
    config["sdlc_schema"] = _resolve_sdlc_schema(sdlc_path)

    config["sdlc_path"] = str(sdlc_path)
    return config


# Vendored project-mappings path. Module-level constant so tests can
# `monkeypatch.setattr` it without renaming the real file (which is racy
# under pytest-xdist + leaves a `.bak-test` orphan if the test crashes
# between rename and `finally`). Resolves to `<plugin-dir>/config/project-mappings.json`
# via `scripts/sdlc_manager.py → ../config/...`.
_VENDORED_PROJECT_MAPPINGS_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "project-mappings.json"
)
_VENDORED_SDLC_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "config" / "sdlc-schema.json"
# Active per-project boards (2026-11-10 migration). Operations (#3), Asgard (#2),
# and Mount Olympus (#1) are retired historical context and NOT active board
# choices. Callers and CLI parsers resolve active choices dynamically via
# ``_active_project_choices()`` from ``project-mappings.json`` so adding or
# retiring future project boards is pure configuration.
DEFAULT_PROJECT_CHOICES = (
    "campps",
    "sovereign-circuit",
    "company",
    "argus",
    "talaria",
    "agent-platform",
    "home-lab",
    "eve-mimir",
    "cognitive-ai-research",
    "ai-native-engine",
)
PROJECT_CHOICES = DEFAULT_PROJECT_CHOICES


def _active_project_choices(config: dict[str, Any] | None = None) -> tuple[str, ...]:
    """Return active project board keys from ``project-mappings.json``."""
    mappings = (
        config.get("project_mappings", {})
        if isinstance(config, dict) and "project_mappings" in config
        else _resolve_project_mappings(get_sdlc_path())
    )
    projects = mappings.get("projects", {}) if isinstance(mappings, dict) else {}
    if isinstance(projects, dict) and projects:
        return tuple(str(k) for k in projects.keys())
    return PROJECT_CHOICES
LIVE_LEGACY_STATUS_ALIASES = {
    "In Progress": "Assigned",
    "In Development": "Assigned",
    "E2E Testing": "In Review",
    "Deployment Ready": "Deploy State",
    "Deployed": "Done",
}


def _resolve_project_mappings(sdlc_path: Path) -> dict[str, Any]:
    """Resolve project-mappings.json via the documented order:
    external override → vendored → remote fallback. Returns {} if all fail."""
    # 1. External override at INFIQUETRA_SDLC_PATH/config/project-mappings.json
    override = sdlc_path / "config" / "project-mappings.json"
    if override.exists():
        with open(override) as f:
            return cast(dict[str, Any], json.load(f))

    # 2. Vendored canonical at <plugin-dir>/config/project-mappings.json
    if _VENDORED_PROJECT_MAPPINGS_PATH.exists():
        with open(_VENDORED_PROJECT_MAPPINGS_PATH) as f:
            return cast(dict[str, Any], json.load(f))

    # 3. Remote fallback via gh api (reads infiquetra-sdlc directly)
    try:
        result = _gh(
            [
                "api",
                f"repos/{ORG}/infiquetra-sdlc/contents/config/project-mappings.json",
                "--jq",
                ".content",
            ]
        )
        if result:
            import base64

            content = base64.b64decode(result.strip()).decode()
            return cast(dict[str, Any], json.loads(content))
    except (GhApiError, RuntimeError):
        pass

    return {}


# Test seam: when set to "1", skip the live GitHub read and resolve from the vendored copy (or
# the local checkout). The package's own test suite sets it for every test, because each
# load_config() otherwise spends one REST call on the operator's token, and a full suite run
# exhausted the hourly budget on 2026-10-04. Production callers never set it.
SDLC_SCHEMA_OFFLINE_ENV = "INFIQUETRA_SDLC_SCHEMA_OFFLINE"


def _resolve_sdlc_schema(sdlc_path: Path) -> dict[str, Any]:
    """Resolve sdlc-schema.json via GitHub main → vendored → local fallback.

    The GitHub read is skipped when ``INFIQUETRA_SDLC_SCHEMA_OFFLINE=1`` (see
    ``SDLC_SCHEMA_OFFLINE_ENV``).
    """
    try:
        if os.environ.get(SDLC_SCHEMA_OFFLINE_ENV) == "1":
            raise GhApiError("live schema read skipped: INFIQUETRA_SDLC_SCHEMA_OFFLINE=1")
        result = _gh(
            [
                "api",
                f"repos/{ORG}/infiquetra-sdlc/contents/config/sdlc-schema.json?ref=main",
                "--jq",
                ".content",
            ]
        )
        if result:
            import base64

            content = base64.b64decode(result.strip()).decode()
            return cast(dict[str, Any], json.loads(content))
    except Exception:
        # Broad by design (matching load_config's remote fallback): any gh
        # failure OR undecodable/unparseable payload must degrade to the
        # vendored copy, never crash the caller (W10 repair: a stubbed or
        # malformed gh result previously escaped as UnicodeDecodeError).
        pass

    if _VENDORED_SDLC_SCHEMA_PATH.exists():
        with open(_VENDORED_SDLC_SCHEMA_PATH) as f:
            return cast(dict[str, Any], json.load(f))

    local_fallback = sdlc_path / "config" / "sdlc-schema.json"
    if local_fallback.exists():
        with open(local_fallback) as f:
            return cast(dict[str, Any], json.load(f))

    return {}


def _stage_flow_rules() -> dict[str, Any]:
    """The schema's `workflows.stage_flow` block, via one _resolve_sdlc_schema() call (R49, sdlc#91).

    Resolving through `_resolve_sdlc_schema()` keeps GitHub main as the live
    source and the vendored copy as the offline fallback, so the vocabulary lives
    in one versioned place instead of a second hardcoded Python copy (the W10
    repair retired `_TEAM_SAFE_STATUSES`, whose team-keyed literal "Shaping"/
    "Idea" no longer exist in the board Status vocabulary).
    """
    schema = _resolve_sdlc_schema(get_sdlc_path())
    stage_flow = schema.get("workflows", {}).get("stage_flow", {})
    return stage_flow if isinstance(stage_flow, dict) else {}


def _stage_entry_options() -> dict[str, str]:
    """Stage -> entry Status (the FIRST configured option of the Stage's list)."""
    return {
        stage: options[0]
        for stage, options in _stage_flow_rules().get("stage_statuses", {}).items()
        if options
    }


def get_project_config(config: dict, project_name: str) -> dict:
    """Get config for a specific project."""
    projects = config.get("project_mappings", {}).get("projects", {})
    if project_name not in projects:
        _error(f"Unknown project: {project_name}. Known projects: {', '.join(projects.keys())}")
        sys.exit(1)
    return cast(dict, projects[project_name])


def _project_board_key(project_name: str, proj: dict) -> str:
    """Return the SDLC schema board key for a project mapping."""
    if proj.get("board_key"):
        return cast(str, proj["board_key"])
    if project_name == "mount-olympus":
        return "olympus"
    return project_name.replace("-", "_")


def _project_workflow_name(schema: dict, project_name: str, proj: dict) -> str:
    """Return the workflow name for a project mapping."""
    if proj.get("workflow"):
        return cast(str, proj["workflow"])
    board_key = _project_board_key(project_name, proj)
    board = schema.get("boards", {}).get(board_key, {})
    workflow = board.get("workflow")
    if workflow:
        return cast(str, workflow)
    return "olympus_execution" if project_name == "mount-olympus" else "intent_flow"


def _project_workflow(config: dict, project_name: str, proj: dict) -> dict:
    """Return the workflow config for a project, or an empty fallback."""
    schema = config.get("sdlc_schema", {})
    workflow_name = _project_workflow_name(schema, project_name, proj)
    return cast(dict, schema.get("workflows", {}).get(workflow_name, {}))


def _status_order(
    config: dict, project_name: str, proj: dict, columns: dict | None = None
) -> list[str]:
    """Return schema-backed display order with live/legacy statuses appended."""
    workflow = _project_workflow(config, project_name, proj)
    ordered = list(workflow.get("statuses", []))

    if project_name == "mount-olympus" and "In Progress" not in ordered:
        # Live Olympus still exposes this option. Keep it visible without
        # making it canonical in the SDLC schema.
        insert_at = ordered.index("In Review") if "In Review" in ordered else len(ordered)
        ordered.insert(insert_at, "In Progress")

    for status in workflow.get("pause_states", []):
        if status not in ordered:
            ordered.append(status)

    if columns:
        for status in columns:
            if status not in ordered:
                ordered.append(status)

    if "No Status" not in ordered:
        ordered.append("No Status")
    return ordered


def _terminal_statuses(config: dict, project_name: str, proj: dict) -> list[str]:
    workflow = _project_workflow(config, project_name, proj)
    statuses = list(workflow.get("terminal_statuses", []))
    if project_name == "mount-olympus" and "Deployed" not in statuses:
        statuses.append("Deployed")
    return statuses or ["Done"]


def _cycle_start_statuses(project_name: str) -> list[str]:
    if project_name == "mount-olympus":
        return ["Assigned", "In Progress", "In Development"]
    return ["Active"]


def _active_age_thresholds(config: dict, project_name: str, proj: dict) -> dict[str, int]:
    workflow = _project_workflow(config, project_name, proj)
    statuses = list(workflow.get("statuses", []))
    if project_name == "mount-olympus":
        return {
            "Ready": 2,
            "Planning": 2,
            "Assigned": 5,
            "In Progress": 5,
            "In Review": 2,
        }
    terminal_statuses = _terminal_statuses(config, project_name, proj)
    return {status: 3 for status in statuses if status not in terminal_statuses}


def _legacy_status_hint(status: str, available: list[str]) -> str | None:
    """Return a migration hint when an old status name is requested."""
    alias = LIVE_LEGACY_STATUS_ALIASES.get(status)
    if not alias:
        return None
    if alias in available:
        return f"'{status}' is legacy; use '{alias}' on this board."
    return f"'{status}' is legacy; usually maps to '{alias}', which is not available here."


def get_projects_for_repo(config: dict, repo_name: str) -> list[dict]:
    """Return list of project configs that this repo belongs to."""
    mappings = config.get("project_mappings", {})
    excluded = mappings.get("excluded_repositories", [])
    if repo_name in excluded:
        return []

    special = mappings.get("special_mappings", {})
    projects = mappings.get("projects", {})
    result = []

    if repo_name in special:
        project_nums = special[repo_name]["projects"]
        for proj in projects.values():
            if proj["number"] in project_nums:
                result.append(proj)
        return result

    for proj in projects.values():
        if repo_name in proj.get("repositories", []):
            result.append(proj)

    return result


# ===========================
# GH CLI WRAPPER + TYPED EXCEPTIONS
# ===========================
# `_gh` is the single subprocess shim; `_classify_gh_error` parses both
# its stderr AND stdout streams to raise the appropriate typed subclass
# (ApiNotFoundError, ApiAlreadyExistsError, ApiAuthError, etc.).
# Replaces fragile `"422" in str(e)` substring matching across the
# flow_* helpers. Downstream handlers catch by type.


class GhApiError(RuntimeError):
    """Base for typed gh-API errors. Carries the parsed HTTP status_code
    when one could be extracted; otherwise None. Also retains both stderr
    AND stdout from the failed call — gh CLI prints the response body
    (often containing the actual error code in JSON) to STDOUT for 4xx/5xx
    failures, while stderr only carries a short summary like
    `gh: Validation Failed (HTTP 422)`. Both are needed for accurate
    classification (verified 2026-05-04 via direct `gh api` reproduction
    of 404 + 422-duplicate-label cases)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        stderr: str | None = None,
        stdout: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.stderr = stderr
        self.stdout = stdout


# N818 — exception class names end in `Error`
class ApiNotFoundError(GhApiError):
    """HTTP 404 from gh api. Used to detect 'label/issue/repo doesn't exist'
    cases without parsing English error strings."""


class ApiAlreadyExistsError(GhApiError):
    """HTTP 422 from gh api when the conflict is a duplicate-resource case
    (sub-issue already linked, label already exists, etc.). Used by the
    flow helpers to honor idempotency contracts.

    Note: 422 is also used by GitHub for general validation failures.
    This class is raised only when the response body matches a duplicate-
    resource pattern. The pattern check inspects BOTH stdout (where gh
    puts the JSON body — `{"errors":[{"code":"already_exists",...}]}` for
    label-already-exists; or English text for sub-issue link duplicates)
    AND stderr (which carries only the short status summary). Verified
    2026-05-04 against real GitHub responses."""


class ApiRateLimitedError(GhApiError):
    """HTTP 403 with rate-limit signals, or 429."""


class ApiAuthError(GhApiError):
    """HTTP 401 or 403 (non-rate-limit)."""


# Status-code parser. gh CLI prints stderr like:
#   "gh: Not Found (HTTP 404)"
#   "gh: Validation Failed (HTTP 422)"
# AND prints the JSON response body to stdout, e.g.:
#   {"message":"Not Found","status":"404"}
#   {"message":"Validation Failed","errors":[{"resource":"Label",
#    "code":"already_exists","field":"name"}],"status":"422"}
# Both streams are inspected. Verified 2026-05-04 by reproducing each
# error type against the real GitHub API.
_HTTP_STATUS_RE = re.compile(r"HTTP\s+(\d{3})\b", re.IGNORECASE)
# The structured indicator: GitHub's JSON error body uses these `code:`
# values for resource-already-exists. This is the canonical signal.
_DUPLICATE_RESOURCE_CODES = (
    '"code":"already_exists"',  # label-already-exists, etc. (no whitespace)
    '"code": "already_exists"',  # same with whitespace variant
)
# English-text fallback hints for cases where gh emits the message but
# not the structured code (e.g., sub-issue link duplicate where the
# response body uses different wording).
_DUPLICATE_RESOURCE_HINTS = (
    "already exists",
    "already a child",
    "already linked",
    "name has already been taken",
)


def _classify_gh_error(
    stderr: str,
    returncode: int,
    stdout: str = "",
) -> RuntimeError:
    """Inspect gh CLI stderr + stdout, return the appropriate exception
    type. Public for tests; called from `_gh` on non-zero exit.

    `stdout` defaults to "" for back-compat with tests written before
    the dual-stream classifier — passing only stderr still works for
    tests that synthesize stderr containing both status + body."""
    msg = stderr.strip() if stderr else "Unknown error"
    full = f"gh command failed: {msg}"

    # Status extraction — check stderr first (where gh puts the summary
    # `(HTTP NNN)` line), fall back to stdout JSON's `"status":"NNN"`.
    match = _HTTP_STATUS_RE.search(stderr)
    if not match:
        match = re.search(r'"status"\s*:\s*"?(\d{3})"?', stdout)
    status = int(match.group(1)) if match else None

    # Combined haystack for substring searches (both streams)
    combined_lower = (stderr + "\n" + stdout).lower()

    if status == 404:
        return ApiNotFoundError(full, status_code=404, stderr=stderr, stdout=stdout)
    if status in (401, 403):
        # Distinguish rate-limit from auth (rate-limit signals appear
        # in both streams)
        if "rate limit" in combined_lower or "x-ratelimit" in combined_lower:
            return ApiRateLimitedError(full, status_code=status, stderr=stderr, stdout=stdout)
        return ApiAuthError(full, status_code=status, stderr=stderr, stdout=stdout)
    if status == 429:
        return ApiRateLimitedError(full, status_code=429, stderr=stderr, stdout=stdout)
    if status == 422:
        # Duplicate-resource detection: structured `"code":"already_exists"`
        # in stdout JSON is the canonical signal; English-text hints in
        # stderr are the fallback.
        body_combined = stderr + stdout  # both streams, case-preserving for code match
        if any(code in body_combined for code in _DUPLICATE_RESOURCE_CODES):
            return ApiAlreadyExistsError(full, status_code=422, stderr=stderr, stdout=stdout)
        if any(hint in combined_lower for hint in _DUPLICATE_RESOURCE_HINTS):
            return ApiAlreadyExistsError(full, status_code=422, stderr=stderr, stdout=stdout)
        # Other 422s (validation failures) fall through to generic GhApiError
        return GhApiError(full, status_code=422, stderr=stderr, stdout=stdout)

    # Any other status / no parseable status
    return GhApiError(full, status_code=status, stderr=stderr, stdout=stdout)


# Backward-compat aliases for callers using the original names. Removable
# once a deprecation cycle has elapsed; kept here so any in-flight branches
# can still merge cleanly.
ApiNotFound = ApiNotFoundError
ApiAlreadyExists = ApiAlreadyExistsError
ApiRateLimited = ApiRateLimitedError


def _gh(args: list[str], input_data: str | None = None, capture: bool = True) -> str:
    """Run gh CLI command. Raises a typed GhApiError subclass on non-zero
    exit (ApiNotFoundError for 404, ApiAlreadyExistsError for duplicate-
    resource 422, ApiRateLimitedError / ApiAuthError as appropriate,
    GhApiError otherwise).
    Callers can catch the base GhApiError or RuntimeError."""
    cmd = ["gh"] + args
    try:
        result = subprocess.run(
            cmd,
            input=input_data,
            capture_output=capture,
            text=True,
            timeout=60,
        )
        if result.returncode != 0:
            # Pass BOTH streams to the classifier — gh prints the JSON
            # error body to stdout for 4xx/5xx responses; stderr only
            # carries the short summary line.
            raise _classify_gh_error(
                result.stderr or "",
                result.returncode,
                stdout=result.stdout or "",
            )
        return result.stdout.strip() if capture else ""
    except subprocess.TimeoutExpired:
        raise GhApiError("gh command timed out after 60s") from None
    except FileNotFoundError:
        _error("gh CLI not found. Install from: https://cli.github.com/")
        sys.exit(1)


def _graphql(query: str, variables: dict | None = None) -> dict:
    """Execute a GraphQL query via gh CLI."""
    payload: dict[str, Any] = {"query": query}
    if variables:
        payload["variables"] = variables

    args = ["api", "graphql", "--input", "-"]
    result = _gh(args, input_data=json.dumps(payload))
    data = json.loads(result)

    if "errors" in data:
        raise RuntimeError(f"GraphQL errors: {data['errors']}")
    return cast(dict, data.get("data", {}))


def _issue_or_pull_request_node(repo_data: dict[str, Any]) -> dict[str, Any] | None:
    """Return the resolved Issue/PullRequest union node, if present."""
    node = repo_data.get("issueOrPullRequest")
    if isinstance(node, dict):
        return cast(dict[str, Any], node)
    return None


def _rest_get(path: str) -> Any:
    """Execute a REST GET via gh CLI."""
    result = _gh(["api", path])
    return json.loads(result)


# ===========================
# PAGINATION EXHAUSTION (#424)
# ===========================
# A truncated list read silently treated as "the whole list" is the fleet
# defect pattern named in docs/plans/2026-07-03-plugin-fleet-grounding-brief.md
# §7 pattern 3 (item-list pagination silently truncating at 200 of 375
# items). `paginate_or_raise` is the single shared loop every list-fetch call
# site (GraphQL cursor-based or REST page-number-based) should route through:
# it keeps fetching pages until the caller's `fetch_page` reports a real
# terminal signal (`next_token is None`), and raises `PaginationExhaustedError`
# — rather than silently returning whatever partial list it has accumulated —
# if `max_pages` is exhausted first. A misbehaving/runaway upstream is a
# defect to surface, never a partial result to swallow.


class PaginationExhaustedError(RuntimeError):
    """Raised when a paginated fetch does not reach a terminal page within
    the safety cap — a truncated read is a defect, not a valid partial list."""


def paginate_or_raise(
    fetch_page: Callable[[Any], tuple[list[Any], Any | None]],
    *,
    max_pages: int = 200,
) -> list[Any]:
    """Fetch every page via `fetch_page` until it signals termination.

    `fetch_page(token)` returns `(items, next_token)`. `token` starts as
    `None` on the first call. `next_token is None` is the ONLY accepted
    "no more pages" signal; any other value causes another call with that
    token. If `max_pages` calls happen without a `None` next_token, raises
    `PaginationExhaustedError` instead of returning the partial list — a
    silent 200-of-375-item truncation must fail loud, not slip through.
    """
    all_items: list[Any] = []
    token: Any = None
    for _ in range(max_pages):
        items, next_token = fetch_page(token)
        all_items.extend(items)
        if next_token is None:
            return all_items
        token = next_token
    raise PaginationExhaustedError(
        f"pagination did not terminate within {max_pages} pages "
        f"({len(all_items)} items fetched so far); refusing to silently truncate"
    )


def _rest_list_paginated(path: str, *, per_page: int = 100, max_pages: int = 50) -> list[Any]:
    """Fully paginate a REST GET that returns a JSON array (e.g. labels,
    milestones), via `paginate_or_raise`. Uses the standard `page`/`per_page`
    REST pagination params; a returned page shorter than `per_page` is the
    terminal signal (GitHub REST never pads a final page)."""
    sep = "&" if "?" in path else "?"

    def _fetch_page(page: int | None) -> tuple[list[Any], int | None]:
        page_num = page or 1
        batch = _rest_get(  # pagination-lint: allow (this IS the paginated fetch)
            f"{path}{sep}per_page={per_page}&page={page_num}"
        )
        if not isinstance(batch, list):
            raise RuntimeError(f"expected a JSON array from {path!r}, got {type(batch).__name__}")
        next_page = page_num + 1 if len(batch) == per_page else None
        return batch, next_page

    return paginate_or_raise(_fetch_page, max_pages=max_pages)


def _rest_post(path: str, body: dict) -> Any:
    """Execute a REST POST via gh CLI."""
    result = _gh(["api", "--method", "POST", path, "--input", "-"], input_data=json.dumps(body))
    return json.loads(result)


def _rest_patch(path: str, body: dict) -> Any:
    """Execute a REST PATCH via gh CLI."""
    result = _gh(["api", "--method", "PATCH", path, "--input", "-"], input_data=json.dumps(body))
    return json.loads(result)


def _rest_put(path: str, body: dict) -> Any:
    """Execute a REST PUT via gh CLI."""
    result = _gh(["api", "--method", "PUT", path, "--input", "-"], input_data=json.dumps(body))
    return json.loads(result)


def _rest_delete(path: str, body: dict | None = None) -> Any:
    """Execute a REST DELETE via gh CLI. May return empty body (e.g. 204 No Content)."""
    args = ["api", "--method", "DELETE", path]
    input_data = None
    if body is not None:
        args.extend(["--input", "-"])
        input_data = json.dumps(body)
    result = _gh(args, input_data=input_data)
    return json.loads(result) if result else ""


# ===========================
# OUTPUT HELPERS
# ===========================


def _out(data: Any, fmt: str = "text") -> None:
    """Output data in the requested format."""
    if fmt == "json":
        print(json.dumps(data, indent=2, default=str))
    else:
        print(data if isinstance(data, str) else json.dumps(data, indent=2, default=str))


def _error(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)


def _warn(msg: str) -> None:
    print(f"WARNING: {msg}", file=sys.stderr)


# ===========================
# GRAPHQL QUERIES
# ===========================

QUERY_GET_ITEM_NODE_ID = """
query($org: String!, $repo: String!, $number: Int!) {
  repository(owner: $org, name: $repo) {
    issueOrPullRequest(number: $number) {
      __typename
      ... on Issue { id number title }
      ... on PullRequest { id number title }
    }
  }
}
"""

QUERY_ADD_ITEM_TO_PROJECT = """
mutation($projectId: ID!, $contentId: ID!) {
  addProjectV2ItemById(input: {projectId: $projectId, contentId: $contentId}) {
    item { id }
  }
}
"""

QUERY_ARCHIVE_ITEM = """
mutation($projectId: ID!, $itemId: ID!) {
  archiveProjectV2Item(input: {projectId: $projectId, itemId: $itemId}) {
    item { id }
  }
}
"""

QUERY_SET_FIELD_VALUE = """
mutation($projectId: ID!, $itemId: ID!, $fieldId: ID!, $optionId: String!) {
  updateProjectV2ItemFieldValue(input: {
    projectId: $projectId
    itemId: $itemId
    fieldId: $fieldId
    value: { singleSelectOptionId: $optionId }
  }) { projectV2Item { id } }
}
"""

# Single-select option sets are OVERWRITTEN whole (there is no add-one-option
# mutation): `UpdateProjectV2FieldInput.singleSelectOptions` — "Empty input is
# ignored, provided values overwrite existing options, and existing options
# should be fetched for partial updates." An option keeps its identity (and
# every item value pointing at it) only if its existing id is resubmitted;
# omitting the id mints a new option and clears every item value that pointed
# at the old one. `update_field_single_select_options` is the only call site
# this mutation should ever have — it refuses any submission that is not the
# complete desired list with the existing id on every retained or renamed
# option, BEFORE the mutation is sent.
QUERY_UPDATE_FIELD_OPTIONS = """
mutation($fieldId: ID!, $options: [ProjectV2SingleSelectFieldOptionInput!]!) {
  updateProjectV2Field(input: {
    fieldId: $fieldId
    singleSelectOptions: $options
  }) {
    projectV2Field {
      ... on ProjectV2SingleSelectField {
        id
        name
        options { id name color description }
      }
    }
  }
}
"""

QUERY_GET_SINGLE_SELECT_FIELD = """
query($fieldId: ID!) {
  node(id: $fieldId) {
    ... on ProjectV2SingleSelectField {
      id
      name
      options { id name color description }
    }
  }
}
"""

QUERY_GET_PROJECT_ITEMS = """
query($org: String!, $number: Int!, $cursor: String) {
  organization(login: $org) {
    projectV2(number: $number) {
      id
      title
      items(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          createdAt
          updatedAt
          content {
            ... on Issue {
              number title url state
              labels(first: 20) { nodes { name } }
              repository { name }
              milestone { title dueOn }
            }
            ... on PullRequest {
              number title url state
              labels(first: 20) { nodes { name } }
              repository { name }
            }
          }
          fieldValues(first: 20) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2SingleSelectField { name id } }
              }
              ... on ProjectV2ItemFieldDateValue {
                date
                field { ... on ProjectV2Field { name id } }
              }
              ... on ProjectV2ItemFieldTextValue {
                text
                field { ... on ProjectV2Field { name id } }
              }
            }
          }
        }
      }
    }
  }
}
"""

QUERY_GET_PROJECT_FIELDS = """
query($org: String!, $number: Int!, $cursor: String) {
  organization(login: $org) {
    projectV2(number: $number) {
      id
      title
      fields(first: 30, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          ... on ProjectV2Field {
            id name dataType
          }
          ... on ProjectV2SingleSelectField {
            id name
            options { id name color description }
          }
          ... on ProjectV2IterationField {
            id name
          }
        }
      }
    }
  }
}
"""

QUERY_GET_ITEM_LABELS = """
# pagination-lint: allow (a single issue/PR never carries >30 labels; a cursor
# loop here would cost a round trip per read for a bound that cannot be reached)
query($org: String!, $repo: String!, $number: Int!) {
  repository(owner: $org, name: $repo) {
    issueOrPullRequest(number: $number) {
      __typename
      ... on Issue { labels(first: 30) { nodes { name } } }
      ... on PullRequest { labels(first: 30) { nodes { name } } }
    }
  }
}
"""

QUERY_GET_MIMIR_OBJECTIVE_FIELDS = """
# pagination-lint: allow (a single issue sits on a handful of projects, never
# >100, and each carries far fewer than 100 field values)
query($org: String!, $repo: String!, $number: Int!) {
  repository(owner: $org, name: $repo) {
    issue(number: $number) {
      projectItems(first: 100) {
        nodes {
          project { title number }
          fieldValues(first: 100) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2SingleSelectField { name } }
              }
            }
          }
        }
      }
    }
  }
}
"""

QUERY_GET_LIFECYCLE_FIELD_BOARDS = """
# pagination-lint: allow (a single issue sits on a handful of projects, never
# >100, and each carries far fewer than 100 field values)
query($org: String!, $repo: String!, $number: Int!) {
  repository(owner: $org, name: $repo) {
    issue(number: $number) {
      projectItems(first: 100) {
        nodes {
          id
          project { id title number }
          fieldValues(first: 100) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2SingleSelectField { name } }
              }
            }
          }
        }
      }
    }
  }
}
"""

QUERY_GET_ISSUE_TIMELINE = """
query($org: String!, $repo: String!, $number: Int!, $cursor: String) {
  repository(owner: $org, name: $repo) {
    issue(number: $number) {
      title
      createdAt
      closedAt
      timelineItems(first: 100, after: $cursor,
        itemTypes: [PROJECT_V2_ITEM_FIELD_VALUE_EVENT]) {
        pageInfo { hasNextPage endCursor }
        nodes {
          ... on ProjectV2ItemFieldValueEvent {
            createdAt
            previousProjectV2ItemFieldValue {
              ... on ProjectV2ItemFieldSingleSelectValue { name }
            }
            projectV2ItemFieldValue {
              ... on ProjectV2ItemFieldSingleSelectValue { name }
            }
          }
        }
      }
    }
  }
}
"""


QUERY_GET_SIX_STATE_ITEMS = """
query($org: String!, $number: Int!, $cursor: String) {
  organization(login: $org) {
    projectV2(number: $number) {
      id
      title
      items(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          createdAt
          updatedAt
          content {
            __typename
            ... on Issue {
              number title url state stateReason updatedAt
              labels(first: 30) { nodes { name } }
              assignees(first: 10) { nodes { login } }
              repository { name nameWithOwner }
              milestone { title dueOn }
              subIssuesSummary { total completed percentCompleted }
            }
            ... on PullRequest {
              number title url state updatedAt
              labels(first: 30) { nodes { name } }
              assignees(first: 10) { nodes { login } }
              repository { name nameWithOwner }
            }
          }
          fieldValues(first: 20) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2SingleSelectField { name id } }
              }
              ... on ProjectV2ItemFieldDateValue {
                date
                field { ... on ProjectV2Field { name id } }
              }
              ... on ProjectV2ItemFieldTextValue {
                text
                field { ... on ProjectV2Field { name id } }
              }
            }
          }
        }
      }
    }
  }
}
"""


# ===========================
# BOARD OPERATIONS
# ===========================


def get_project_items_six_state(project_number: int) -> tuple[str, list[dict]]:
    """Fetch board items with read-only metadata needed for the six-state view."""
    project_id_box: dict[str, str] = {"id": ""}

    def _fetch_page(cursor: str | None) -> tuple[list[dict], str | None]:
        data = _graphql(
            QUERY_GET_SIX_STATE_ITEMS,
            {
                "org": ORG,
                "number": project_number,
                "cursor": cursor,
            },
        )
        proj = data.get("organization", {}).get("projectV2", {})
        if not project_id_box["id"]:
            project_id_box["id"] = proj.get("id", "")

        items_data = proj.get("items", {})
        page_info = items_data.get("pageInfo", {})
        next_cursor = page_info.get("endCursor") if page_info.get("hasNextPage") else None
        return items_data.get("nodes", []), next_cursor

    all_items = paginate_or_raise(_fetch_page)
    return project_id_box["id"], all_items


def get_project_items(project_number: int) -> tuple[str, list[dict]]:
    """Fetch all items from a project, returning (project_id, items).

    Routes through `paginate_or_raise` (#424) so a runaway/misbehaving
    upstream response raises `PaginationExhaustedError` instead of this
    function silently returning a partial item list."""
    project_id_box: dict[str, str] = {"id": ""}

    def _fetch_page(cursor: str | None) -> tuple[list[dict], str | None]:
        data = _graphql(
            QUERY_GET_PROJECT_ITEMS,
            {
                "org": ORG,
                "number": project_number,
                "cursor": cursor,
            },
        )
        proj = data.get("organization", {}).get("projectV2", {})
        if not project_id_box["id"]:
            project_id_box["id"] = proj.get("id", "")

        items_data = proj.get("items", {})
        page_info = items_data.get("pageInfo", {})
        next_cursor = page_info.get("endCursor") if page_info.get("hasNextPage") else None
        return items_data.get("nodes", []), next_cursor

    all_items = paginate_or_raise(_fetch_page)
    return project_id_box["id"], all_items


def get_project_fields(
    project_number: int,
    *,
    max_pages: int = 200,
) -> tuple[str, list[dict[str, Any]]]:
    """Fetch all fields from a project, returning (project_id, fields).

    Routes through `paginate_or_raise` (#424, #584) so a runaway/misbehaving
    upstream response raises `PaginationExhaustedError` instead of this
    function silently returning a partial field list."""
    project_id_box: dict[str, str] = {"id": ""}

    def _fetch_page(cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
        data = _graphql(
            QUERY_GET_PROJECT_FIELDS,
            {
                "org": ORG,
                "number": project_number,
                "cursor": cursor,
            },
        )
        proj = data.get("organization", {}).get("projectV2") or {}
        if not project_id_box["id"]:
            project_id_box["id"] = proj.get("id", "")

        fields_data = proj.get("fields", {})
        page_info = fields_data.get("pageInfo", {})
        next_cursor = page_info.get("endCursor") if page_info.get("hasNextPage") else None
        return fields_data.get("nodes", []), next_cursor

    all_fields = paginate_or_raise(_fetch_page, max_pages=max_pages)
    return project_id_box["id"], all_fields


def get_item_status(item: dict) -> str:
    """Extract Status field value from a project item."""
    for fv in item.get("fieldValues", {}).get("nodes", []):
        field_name = fv.get("field", {}).get("name", "")
        if field_name == "Status":
            return cast(str, fv.get("name", ""))
    return ""


def get_item_field_value(item: dict, field_name: str) -> str:
    """Extract any single-select or text field value."""
    for fv in item.get("fieldValues", {}).get("nodes", []):
        fn = fv.get("field", {}).get("name", "")
        if fn == field_name:
            return cast(str, fv.get("name", "") or fv.get("text", "") or fv.get("date", ""))
    return ""


def get_item_age_days(item: dict) -> float:
    """Get age of item in days (from createdAt)."""
    created = item.get("createdAt", "")
    if not created:
        return 0
    dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
    return (datetime.now(UTC) - dt).total_seconds() / 86400


def board_view_six_state(project_name: str, status_filter: str | None, fmt: str) -> None:
    """Read-only projection of board items into the six operator states."""
    import six_state_view

    config = load_config()
    proj = get_project_config(config, project_name)
    _, items = get_project_items_six_state(proj["number"])
    projection = six_state_view.project_board(
        items,
        project=project_name,
        status_filter=status_filter,
    )
    if fmt == "json":
        _out(projection, fmt)
        return
    print(six_state_view.format_six_state_text(projection, project_label=proj["name"]))


def board_view(project_name: str, status_filter: str | None, fmt: str) -> None:
    """View project board items grouped by column."""
    config = load_config()
    proj = get_project_config(config, project_name)
    project_id, items = get_project_items(proj["number"])

    # Group by status
    columns: dict[str, list[dict]] = {}
    for item in items:
        status = get_item_status(item)
        if not status:
            status = "No Status"
        if status_filter and status != status_filter:
            continue
        columns.setdefault(status, []).append(item)

    column_order = _status_order(config, project_name, proj, columns)

    if fmt == "json":
        _out({"project": project_name, "columns": columns}, fmt)
        return

    print(f"\n{'=' * 60}")
    print(f"  {proj['name']} (Project #{proj['number']})")
    print(f"{'=' * 60}\n")

    for col in column_order:
        col_items = columns.get(col, [])
        if not col_items:
            continue

        # WIP limits are retired (#999): the schema defines none, so columns
        # report a plain count without limit decoration.
        print(f"### {col} [{len(col_items)} items]")
        for item in col_items:
            content = item.get("content", {})
            repo = content.get("repository", {}).get("name", "unknown")
            number = content.get("number", "?")
            title = content.get("title", "")[:60]
            age = get_item_age_days(item)
            labels = [la["name"] for la in content.get("labels", {}).get("nodes", [])]
            type_label = next(
                (
                    la
                    for la in labels
                    if la in ["capability", "enhancement", "defect", "exploration"]
                ),
                "",
            )
            print(f"  - [{type_label or 'unknown'}] {repo}#{number}: {title} (age: {age:.0f}d)")
        print()


def board_add(
    repo: str,
    number: int,
    fmt: str,
    config: dict | None = None,
    project_name: str | None = None,
    project_names: list[str] | None = None,
    strict: bool = False,
) -> None:
    """Add issue/PR to correct project(s).

    Native Projects-v2 multi-membership: one item node id is added to each
    resolved project as an INDEPENDENT membership (not a clone — see KTD10).
    Each project keeps its own per-board Status.

    Project resolution precedence (first non-empty wins):
      1. ``project_names`` — explicit list of named projects (repeatable
         ``--project`` on the CLI). Order-preserving de-dup; add to exactly
         those boards.
      2. ``project_name`` — a single explicit named project (back-compat).
      3. neither given — fall back to ``get_projects_for_repo`` (the repo →
         project mapping), unchanged.

    Per-project fault isolation: one project's add failing is captured in the
    results and does not abort adds to the remaining projects.
    """
    if not config:
        config = load_config()

    if project_names:
        # Explicit multi-membership: resolve each named project, order-
        # preserving de-dup so a repeated --project doesn't add twice.
        seen: set[str] = set()
        ordered: list[str] = []
        for name in project_names:
            if name in seen:
                continue
            seen.add(name)
            ordered.append(name)
        projects = [get_project_config(config, n) for n in ordered]
    elif project_name:
        projects = [get_project_config(config, project_name)]
    else:
        projects = get_projects_for_repo(config, repo)
    if not projects:
        mappings = config.get("project_mappings", {})
        excluded = mappings.get("excluded_repositories", [])
        if repo in excluded:
            print(f"Repo '{repo}' is excluded from project automation.")
        else:
            print(f"Repo '{repo}' is not mapped to any project. Add manually if needed.")
        return

    # Get item node ID
    data = _graphql(QUERY_GET_ITEM_NODE_ID, {"org": ORG, "repo": repo, "number": number})
    repo_data = data.get("repository") or {}
    item_data = _issue_or_pull_request_node(repo_data)
    if not item_data:
        _error(f"Could not find issue/PR #{number} in {ORG}/{repo}")
        sys.exit(1)
    item_id = item_data["id"]

    results = []
    for proj in projects:
        try:
            _graphql(
                QUERY_ADD_ITEM_TO_PROJECT,
                {
                    "projectId": proj["id"],
                    "contentId": item_id,
                },
            )
            results.append(f"Added {repo}#{number} to '{proj['name']}' (#{proj['number']})")

            # Sync label fields if project has label_fields config
            if "label_fields" in proj:
                sync_results = _sync_label_fields_for_item(repo, number, proj, item_id)
                results.extend(sync_results)
        except Exception as e:
            if strict:
                raise RuntimeError(f"Failed to add to '{proj['name']}': {e}") from e
            results.append(f"Failed to add to '{proj['name']}': {e}")

    _out("\n".join(results), fmt)


def board_move(
    repo: str, number: int, status: str, fmt: str, project_name: str | None = None
) -> bool:
    """Move item's Status across every board carrying the issue.

    W6 (KTD13): the Status write routes through the constrained cross-board
    mutation, which does its own board discovery from the issue's
    projectItems — the per-project resolution loop and its
    except-and-continue (a board-by-board best-effort write) are gone, since
    a multi-board issue must end at one Status everywhere or nowhere
    (R40/R67). ``project_name`` is validated against the carrying boards,
    never obeyed as a single-board restriction.

    `#609` fail-loud contract holds: an ordinary failure returns ``False``
    and the CLI arm raises SystemExit(1). A LifecycleMutationHaltError — the
    boards are divergent and a restore failed — propagates instead of
    degrading to an ordinary failed move (KTD13 carve-out).
    """
    try:
        evidence = _set_lifecycle_field_cross_board(
            repo, number, "Status", status, requested_project=project_name
        )
    except LifecycleMutationHaltError:
        raise
    except Exception as e:
        _out(f"Failed to move: {e}", fmt)
        return False
    evidence["action"] = "board-move"
    _out(evidence, fmt)
    return True


def board_archive(project_name: str, dry_run: bool, fmt: str) -> None:
    """Archive items in terminal workflow statuses."""
    config = load_config()
    proj = get_project_config(config, project_name)
    project_id, items = get_project_items(proj["number"])

    terminal_statuses = set(_terminal_statuses(config, project_name, proj))
    terminal_items = [i for i in items if get_item_status(i) in terminal_statuses]

    if dry_run:
        print(
            f"DRY RUN: Would archive {len(terminal_items)} terminal items "
            f"from '{proj['name']}' ({', '.join(sorted(terminal_statuses))}):"
        )
        for item in terminal_items:
            content = item.get("content", {})
            print(
                f"  - {content.get('repository', {}).get('name', '?')}#{content.get('number', '?')}: {content.get('title', '')[:50]}"
            )
        return

    results = []
    for item in terminal_items:
        content = item.get("content", {})
        label = f"{content.get('repository', {}).get('name', '?')}#{content.get('number', '?')}"
        try:
            _graphql(
                QUERY_ARCHIVE_ITEM,
                {
                    "projectId": project_id,
                    "itemId": item["id"],
                },
            )
            results.append(f"Archived {label}")
        except Exception as e:
            results.append(f"Failed to archive {label}: {e}")

    ok = sum(1 for r in results if r.startswith("Archived"))
    _out(f"Archived {ok} items.\n" + "\n".join(results), fmt)


def board_wip(project_name: str, fmt: str) -> None:
    """Show WIP counts per status (limits are retired; the schema defines none)."""
    config = load_config()
    proj = get_project_config(config, project_name)
    _, items = get_project_items(proj["number"])

    columns: dict[str, list[dict]] = {}
    for item in items:
        status = get_item_status(item)
        if status:
            columns.setdefault(status, []).append(item)

    print(f"\nWIP Status — {proj['name']}")
    print("=" * 50)
    if not columns:
        print("  (no cards carrying a Status)")
        return

    for col in _status_order(config, project_name, proj, columns):
        count = len(columns.get(col, []))
        if count:
            print(f"  {col:20} {count:2}")


def board_standup(project_name: str, fmt: str) -> None:
    """Right-to-left board review for standup."""
    config = load_config()
    proj = get_project_config(config, project_name)
    _, items = get_project_items(proj["number"])

    # Group and sort
    columns: dict[str, list[dict]] = {}
    for item in items:
        status = get_item_status(item) or "No Status"
        columns.setdefault(status, []).append(item)

    right_to_left = list(reversed(_status_order(config, project_name, proj, columns)))
    right_to_left = [c for c in right_to_left if c != "No Status"]

    print(f"\n{'=' * 60}")
    print(f"  STANDUP PREP — {proj['name']}")
    print(f"  {datetime.now().strftime('%Y-%m-%d')}")
    print(f"{'=' * 60}\n")

    for col in right_to_left:
        col_items = columns.get(col, [])
        if not col_items:
            print(f"### {col}: (empty)")
            print()
            continue

        print(f"### {col} ({len(col_items)} items)")
        for item in col_items:
            content = item.get("content", {})
            repo = content.get("repository", {}).get("name", "?")
            number = content.get("number", "?")
            title = content.get("title", "")[:55]
            age = get_item_age_days(item)
            labels = [la["name"] for la in content.get("labels", {}).get("nodes", [])]
            blocked = "blocked" in labels
            marker = " BLOCKED" if blocked else ""
            aged = " AGING" if age > 3 else ""
            print(f"  - {repo}#{number}: {title}{marker}{aged} ({age:.0f}d)")
        print()

    # Summary
    terminal = set(_terminal_statuses(config, project_name, proj))
    active_columns = [c for c in right_to_left if c not in terminal and c != "No Status"]
    total_active = sum(len(columns.get(c, [])) for c in active_columns)
    print(f"Summary: {total_active} active items, {len(columns.get('Ready', []))} in Ready")


def board_discover_fields(project_name: str, fmt: str) -> None:
    """Discover all fields and options on a project."""
    config = load_config()
    proj = get_project_config(config, project_name)
    _, fields = get_project_fields(proj["number"])

    if fmt == "json":
        _out({"project": project_name, "fields": fields}, fmt)
        return

    print(f"\nFields for '{proj['name']}' (#{proj['number']})")
    print("=" * 50)
    for field in fields:
        name = field.get("name", "")
        fid = field.get("id", "")
        dtype = field.get("dataType", "")
        options = field.get("options", [])
        print(f"\n  {name} (type: {dtype or 'unknown'})")
        print(f"    ID: {fid}")
        if options:
            for opt in options:
                print(f"    Option: {opt['name']:30} ID: {opt['id']}")


# ===========================
# LABEL OPERATIONS
# ===========================


def _get_item_labels(repo: str, number: int) -> list[str]:
    """Get label names for an issue."""
    data = _graphql(QUERY_GET_ITEM_LABELS, {"org": ORG, "repo": repo, "number": number})
    repo_data = data.get("repository") or {}
    item_data = _issue_or_pull_request_node(repo_data)
    if not item_data:
        return []
    return [n["name"] for n in item_data.get("labels", {}).get("nodes", [])]


def _sync_label_fields_for_item(repo: str, number: int, proj: dict, item_id: str) -> list[str]:
    """Sync initiative/objective labels to project fields. Returns result messages."""
    label_fields = proj.get("label_fields", {})
    if not label_fields:
        return []

    labels = _get_item_labels(repo, number)
    results = []
    project_id = proj["id"]

    for label_prefix, field_config in label_fields.items():
        field_id = field_config.get("field_id", "")
        options = field_config.get("options", {})
        prefix = f"{label_prefix}:"

        matching = [lbl[len(prefix) :] for lbl in labels if lbl.startswith(prefix)]
        if not matching:
            continue

        value = matching[0]
        option_id = options.get(value)

        if not option_id:
            results.append(
                f"No option ID for {label_prefix}:{value} — add it to the field's option set via "
                "'fields set-options --options-file <complete-list.json>' (a one-option write is "
                "refused: option sets are overwritten whole)"
            )
            continue

        try:
            _graphql(
                QUERY_SET_FIELD_VALUE,
                {
                    "projectId": project_id,
                    "itemId": item_id,
                    "fieldId": field_id,
                    "optionId": option_id,
                },
            )
            results.append(f"Set {label_prefix}={value}")
        except Exception as e:
            results.append(f"Failed to set {label_prefix}={value}: {e}")

    return results


def labels_sync_fields(repo: str, number: int, fmt: str) -> None:
    """Sync initiative/objective labels to project single-select fields."""
    config = load_config()
    projects = get_projects_for_repo(config, repo)
    if not projects:
        _error(f"Repo '{repo}' not mapped to any project")
        sys.exit(1)

    all_results = []
    for proj in projects:
        if "label_fields" not in proj:
            continue

        # Find the project item ID
        project_id, items = get_project_items(proj["number"])
        target_item = next(
            (
                i
                for i in items
                if i.get("content", {}).get("number") == number
                and i.get("content", {}).get("repository", {}).get("name") == repo
            ),
            None,
        )
        if not target_item:
            all_results.append(f"Item {repo}#{number} not found in '{proj['name']}'")
            continue

        results = _sync_label_fields_for_item(repo, number, proj, target_item["id"])
        all_results.extend(results)

    _out("\n".join(all_results) if all_results else "No label fields to sync.", fmt)


def labels_audit(repo: str, fmt: str) -> None:
    """Check if repo has all required SDLC labels."""
    config = load_config()
    required_labels = [la["name"] for la in config.get("labels", {}).get("labels", [])]

    # Get existing labels
    try:
        existing_raw = _rest_list_paginated(f"/repos/{ORG}/{repo}/labels")
        existing = {la["name"] for la in existing_raw}
    except Exception as e:
        _error(f"Could not fetch labels from {repo}: {e}")
        sys.exit(1)

    missing = [la for la in required_labels if la not in existing]
    extra = [la for la in existing if la not in required_labels]

    if fmt == "json":
        _out(
            {
                "repo": repo,
                "missing": missing,
                "extra": list(extra),
                "required_count": len(required_labels),
                "existing_count": len(existing),
            },
            fmt,
        )
        return

    print(f"\nLabel Audit: {ORG}/{repo}")
    print(f"Required: {len(required_labels)} | Existing: {len(existing)}")
    if missing:
        print(f"\nMissing ({len(missing)}):")
        for la in missing:
            print(f"  - {la}")
    else:
        print("\nAll required labels present")
    if extra:
        print(f"\nExtra labels ({len(extra)}):")
        for la in list(extra)[:10]:
            print(f"  - {la}")


def labels_deploy(repo: str, fmt: str) -> None:
    """Create/update all SDLC labels in target repo."""
    config = load_config()
    label_defs = config.get("labels", {}).get("labels", [])
    _validate_label_taxonomy(label_defs)

    results = []
    for label in label_defs:
        name = label["name"]
        color = label["color"]
        description = label.get("description", "")

        try:
            _gh(
                [
                    "label",
                    "create",
                    name,
                    "--color",
                    color,
                    "--description",
                    description,
                    "--repo",
                    f"{ORG}/{repo}",
                    "--force",
                ]
            )
            results.append(f"OK: {name}")
        except Exception as e:
            results.append(f"FAIL: {name}: {e}")

    ok = sum(1 for r in results if r.startswith("OK"))
    fail = len(results) - ok
    print(f"\nDeployed labels to {ORG}/{repo}: {ok} ok, {fail} failed")
    if fail:
        for r in results:
            if r.startswith("FAIL"):
                print(f"  {r}")


def _required_issue_taxonomy_labels() -> set[str]:
    required: set[str] = set()
    for labels in _ISSUE_TYPE_LABELS.values():
        required.update(labels)
    return required


def _validate_label_taxonomy(label_defs: list[dict[str, Any]]) -> None:
    """Validate loaded SDLC label definitions before any GitHub label mutation."""
    errors: list[str] = []
    if not label_defs:
        errors.append("label taxonomy has no labels")

    seen: set[str] = set()
    names: set[str] = set()
    for index, label in enumerate(label_defs):
        raw_name = label.get("name", "")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name:
            errors.append(f"label at index {index} is missing a name")
            continue
        if name in seen:
            errors.append(f"{name}: duplicate label name")
        seen.add(name)
        names.add(name)

        raw_color = label.get("color", "")
        color = raw_color.strip() if isinstance(raw_color, str) else ""
        if not color:
            errors.append(f"{name}: missing color")

        description = label.get("description", "") or ""
        if len(description) > MAX_GITHUB_LABEL_DESCRIPTION_LENGTH:
            errors.append(
                f"{name}: description is {len(description)} chars; "
                f"GitHub max is {MAX_GITHUB_LABEL_DESCRIPTION_LENGTH}"
            )

    missing_required = sorted(_required_issue_taxonomy_labels() - names)
    if missing_required:
        errors.append("missing required issue taxonomy labels: " + ", ".join(missing_required))

    if errors:
        details = "\n".join(f"- {error}" for error in errors)
        raise RuntimeError(f"Invalid SDLC label taxonomy:\n{details}")


# Routing labels the auto-label rules carry alongside their content ones.
# Kept beside the issue-type names in `_label_widening_exclusions()` below.
_LABEL_ROUTING_NAMES = frozenset({"needs-plan", "needs-analysis", "needs-triage", "research"})


def _label_widening_exclusions() -> frozenset[str]:
    """Labels the model must NOT be asked about in the labels path (#1035, R14a).

    The configured rules add issue-TYPE labels alongside the content ones --
    `title_contains_capability` adds `capability` and `needs-plan` -- and
    widening the label question with those would make the labels path re-decide
    the issue type, which is the prepare path's judgment.

    A function rather than a module constant because `_ISSUE_TYPES` is defined
    far below this point in the file; evaluating it here at import time would
    raise `NameError`.

    `documentation` is deliberately NOT excluded: the taxonomy pairs it with
    `context-update`, but it is a content label in its own right and one of the
    four the labels reference documents.
    """
    return frozenset(_ISSUE_TYPES) | _LABEL_ROUTING_NAMES


def _suggest_label_union(
    text: str,
    rule_labels: Sequence[str],
    *,
    configured_labels: Sequence[str] = (),
    ask: Callable[..., Any] | None = None,
    client: Any = None,
) -> tuple[list[dict[str, str]], str | None]:
    """The widen-only union of rule-matched and model-suggested labels (#1035).

    Returns the union and, on a failed call, a note naming why the model added
    nothing.  The regular expressions are the floor in both cases: a failure
    degrades to exactly today's rule-derived set, never to nothing.
    """
    try:
        client = client if client is not None else _fleet_commons("typesafe_client")
        ask = ask if ask is not None else client.ask
    except Exception as exc:  # noqa: BLE001 - a missing fleet-core is not a broken command
        # An empty answer map never reaches the client's helpers, so the rule
        # floor renders without one.
        return (
            triage_suggest.union_labels(rule_labels, {}, client=None),
            f"the TypeSafe client could not be loaded ({exc})",
        )

    candidates = triage_suggest.candidate_labels(
        configured_labels, exclude=_label_widening_exclusions()
    )
    questions = triage_suggest.label_questions(candidates)
    state = triage_suggest.build_state(text)

    try:
        result = ask(state, questions)
    except Exception as exc:  # noqa: BLE001 - never let a vendor exception escape the command
        note = f"the request failed ({type(exc).__name__}: {exc})"
        return (
            triage_suggest.union_labels(rule_labels, {}, client=client),
            note,
        )

    if getattr(result, "status", "error") != "ok":
        note = getattr(result, "note", "") or "the request did not succeed"
        return (
            triage_suggest.union_labels(rule_labels, {}, client=client),
            f"{getattr(result, 'status', 'error')}: {note}",
        )

    union = triage_suggest.union_labels(
        rule_labels, dict(getattr(result, "answers", {}) or {}), client=client
    )
    return union, None


def labels_auto_label(
    repo: str,
    number: int,
    fmt: str,
    suggest: bool = False,
    ask: Callable[..., Any] | None = None,
    suggest_client: Any = None,
) -> None:
    """Apply auto-label rules based on issue title/content.

    `--suggest` (#1035) turns this into a read-only advisory: it prints the
    union of the rule-matched labels and the labels a model judged applicable,
    each tagged with its provenance, and applies NOTHING.  Without the flag the
    command posts its regular-expression matches exactly as it always has.
    """
    config = load_config()
    rules = config.get("labels", {}).get("auto_label_rules", {})

    # Get issue title
    try:
        issue_data = _rest_get(f"/repos/{ORG}/{repo}/issues/{number}")
        title = issue_data.get("title", "")
        body = issue_data.get("body", "") or ""
    except Exception as e:
        _error(f"Could not fetch issue: {e}")
        sys.exit(1)

    text = f"{title} {body}"
    labels_to_add = []
    configured_labels: list[str] = []
    for _rule_name, rule in rules.items():
        rule_labels = rule.get("add_labels", [])
        configured_labels.extend(rule_labels)
        pattern = rule.get("pattern", "")
        if re.search(pattern, text, re.IGNORECASE):
            labels_to_add.extend(rule_labels)

    labels_to_add = list(set(labels_to_add))

    if suggest:
        union, note = _suggest_label_union(
            text,
            labels_to_add,
            configured_labels=configured_labels,
            ask=ask,
            client=suggest_client,
        )
        payload: dict[str, Any] = {"repo": repo, "number": number, "union": union}
        if note:
            payload["note"] = note
        if fmt == "json":
            _out(payload, fmt)
        else:
            print(f"Suggested labels for {repo}#{number} (advisory — nothing was applied):")
            for line in triage_suggest.render_union(union):
                print(line)
            if not union:
                print("  (no rule matched and the model suggested none)")
            if note:
                print(f"  model suggestions unavailable: {note}")
        return

    if not labels_to_add:
        print(f"No auto-label rules matched for {repo}#{number}")
        return

    # Apply labels
    try:
        _rest_post(f"/repos/{ORG}/{repo}/issues/{number}/labels", {"labels": labels_to_add})
        print(f"Applied labels to {repo}#{number}: {', '.join(labels_to_add)}")
    except Exception as e:
        _error(f"Failed to apply labels: {e}")


class OptionSetIdentityError(ValueError):
    """A single-select option-set submission would violate identity preservation.

    Raised BEFORE any mutating call. `UpdateProjectV2FieldInput.singleSelectOptions`
    overwrites the whole option set, so a submission that drops a live option (or
    drops a retained option's `id`) clears every item value pointing at it. This
    error is the helper's refusal, not a warning."""


# ProjectV2SingleSelectFieldOptionColor is a closed eight-value enum; anything
# else is an API error waiting to happen on a field that may carry hundreds of
# item values.
VALID_OPTION_COLORS = ("GRAY", "BLUE", "GREEN", "YELLOW", "ORANGE", "RED", "PINK", "PURPLE")


def fetch_single_select_field(field_id: str) -> dict:
    """Fetch one single-select field and its full option list by field id.

    Returns the node dict with `id`, `name`, and `options` (each carrying
    `id`, `name`, `color`, `description`). Raises if the node is not a
    single-select field."""
    data = _graphql(QUERY_GET_SINGLE_SELECT_FIELD, {"fieldId": field_id})
    node = data.get("node") or {}
    if not node or "options" not in node:
        raise ValueError(
            f"field {field_id!r} is not a SINGLE_SELECT field (or does not exist); "
            "option-set mutation is only defined for single-select fields"
        )
    return cast(dict, node)


def _validate_option_set_request(
    desired_options: list[dict],
    current_options: list[dict],
) -> list[dict]:
    """Pre-flight validation for an identity-preserving option-set write.

    Raises `OptionSetIdentityError` on any violation and returns the
    normalized, submission-ready option list. Never touches the network —
    the mutation is composed only after every assertion here passes.

    Contract (V1/V2/V3 of issue infiquetra/infiquetra-sdlc#94):
      * the submitted list must be the COMPLETE desired set — the API
        overwrites the whole option set, and empty input is ignored;
      * every option currently on the field must appear in the submission
        (retire-by-omission is the value-clearing hazard, so the helper
        refuses to drop a live option outright);
      * every retained or renamed option carries its existing `id`; only a
        genuinely new name omits `id`;
      * every submitted colour is inside the eight-value enum;
      * `description` (a REQUIRED `String!` with no default on the live
        input type) is present on EVERY submitted entry: caller's explicit
        value wins, a retained or renamed option whose caller omitted it
        copies the live option's description verbatim, and a genuinely new
        option defaults to `""` — so S8 can never wipe the live descriptions.
    """
    if not desired_options:
        raise OptionSetIdentityError(
            "empty option list refused: the API ignores empty input, so this "
            "submission would silently change nothing — an option-set write "
            "must be the complete desired set"
        )
    if not isinstance(current_options, list):
        raise OptionSetIdentityError("current_options must be a list")
    if not current_options:
        # A lifecycle field on a live board always carries options; an empty
        # current list means the fetch failed or was truncated, and this
        # submission cannot be verified as the complete desired set.
        raise OptionSetIdentityError(
            "live option list is empty: the complete-set guarantee cannot be "
            "verified against a field read as having no options — fetch the "
            "field's live options (fetch_single_select_field) and retry; a "
            "one-option submission against the real field would overwrite the "
            "whole set"
        )

    current_by_id = {o["id"]: o for o in current_options if o.get("id")}
    current_names_ci = {str(o["name"]).casefold() for o in current_options}

    seen_ids: set[str] = set()
    seen_names_ci: set[str] = set()
    submitted: list[dict] = []
    for opt in desired_options:
        if not isinstance(opt, dict):
            raise OptionSetIdentityError(f"option entry is not an object: {opt!r}")
        name = opt.get("name")
        if not isinstance(name, str) or not name.strip():
            raise OptionSetIdentityError(f"option entry has an empty or missing name: {opt!r}")
        opt_id = opt.get("id")
        if opt_id is not None and (not isinstance(opt_id, str) or not opt_id):
            raise OptionSetIdentityError(f"option {name!r} carries an invalid id: {opt_id!r}")
        color = opt.get("color")
        if color not in VALID_OPTION_COLORS:
            raise OptionSetIdentityError(
                f"option {name!r} colour {color!r} is outside the allowed enum "
                f"{list(VALID_OPTION_COLORS)}"
            )
        description = opt.get("description")
        if description is not None and not isinstance(description, str):
            raise OptionSetIdentityError(f"option {name!r} description must be a string or omitted")
        if opt_id is not None and opt_id in seen_ids:
            raise OptionSetIdentityError(f"option id {opt_id!r} submitted more than once")
        name_ci = name.casefold()
        if name_ci in seen_names_ci:
            raise OptionSetIdentityError(f"option name {name!r} submitted more than once")
        seen_ids.add(opt_id or "")
        seen_names_ci.add(name_ci)

        if opt_id is None:
            # Only a genuinely new option may omit its id: a name that collides
            # (even by case alone) with a live option means the caller intends a
            # rename but would instead mint a duplicate and clear every item
            # value pointing at the live option.
            if name_ci in current_names_ci:
                raise OptionSetIdentityError(
                    f"option {name!r} submitted without an id but an option with "
                    "this name already exists on the field — a retained or renamed "
                    "option MUST carry its existing id or its item values are "
                    "cleared, and a same-name new option would duplicate it"
                )
        else:
            if opt_id not in current_by_id:
                raise OptionSetIdentityError(
                    f"option {name!r} carries id {opt_id!r} which does not exist on "
                    "the live field; only ids fetched from the current field "
                    "definition may be submitted"
                )
        entry = {"name": name, "color": color}
        # `ProjectV2SingleSelectFieldOptionInput.description` is a REQUIRED
        # String! with no default: omitting the key makes GitHub reject the
        # variables at coercion, and passing `""` blindly would wipe the live
        # option's description on submit (same attribute-preservation rule as
        # the option id itself, V2). So `description` is ALWAYS present:
        # caller's explicit value wins; a retained or renamed option whose
        # caller omitted it copies the LIVE option's description verbatim; a
        # genuinely new option defaults to "".
        if isinstance(description, str):
            entry_description: str = description
        elif opt_id is not None:
            live_desc = (current_by_id.get(opt_id) or {}).get("description")
            entry_description = live_desc if isinstance(live_desc, str) else ""
        else:
            entry_description = ""
        entry["description"] = entry_description
        if opt_id is not None:
            entry["id"] = opt_id
        submitted.append(entry)

    dropped = [o["name"] for o in current_options if o.get("id") and o["id"] not in seen_ids]
    if dropped:
        raise OptionSetIdentityError(
            f"submission omits live option(s) {dropped}; the API overwrites the "
            "whole option set, so omitting an option DELETES it and clears every "
            "item value pointing at it — the complete desired set is required"
        )
    return submitted


def update_field_single_select_options(
    field_id: str,
    desired_options: list[dict],
    *,
    current_options: list[dict] | None = None,
) -> dict:
    """Replace a single-select field's options, preserving item values.

    The ONLY sanctioned call site for `QUERY_UPDATE_FIELD_OPTIONS`. Fetches
    the live option list (unless `current_options` is supplied — offline
    tests use this seam), validates the submission against it, and only
    then submits the whole desired set. Every retained or renamed option
    carries its existing `id`, so item values follow the option instead of
    being cleared; only genuinely new options omit the id. Refuses — before
    any mutation leaves this process — a submission that is not the
    complete desired set, drops a live option, lacks an existing id on a
    retained option, or uses a colour outside the eight-value enum.

    Returns the read-back field containing the post-write option list; any
    lost option id, changed option name, or lost attribute on an id-carrying
    option is raised as `OptionSetIdentityError` so a silent identity loss
    cannot pass as success.
    """
    if current_options is None:
        current_options = fetch_single_select_field(field_id).get("options", [])
    submitted = _validate_option_set_request(desired_options, current_options)

    data = _graphql(
        QUERY_UPDATE_FIELD_OPTIONS,
        {"fieldId": field_id, "options": submitted},
    )
    field = (data.get("updateProjectV2Field") or {}).get("projectV2Field") or {}
    returned = field.get("options") or []

    returned_by_id = {o.get("id"): o for o in returned}
    for entry in submitted:
        if entry.get("id"):
            if entry["id"] not in returned_by_id:
                raise OptionSetIdentityError(
                    f"post-write readback lost option id {entry['id']!r} "
                    f"(name {entry['name']!r}); refusing to report success"
                )
            got = returned_by_id[entry["id"]]
            if got.get("name") != entry["name"] or got.get("description") != entry["description"]:
                raise OptionSetIdentityError(
                    f"post-write readback altered option id {entry['id']!r} "
                    f"(name {entry['name']!r}): name/description "
                    f"{got.get('name')!r}/{got.get('description')!r} differs from "
                    f"submitted {entry['name']!r}/{entry['description']!r}; "
                    "refusing to report success"
                )
    if len(returned) != len(submitted):
        raise OptionSetIdentityError(
            f"post-write readback carries {len(returned)} options but "
            f"{len(submitted)} were submitted; refusing to report success"
        )
    return field


def fields_create_option(project_name: str, field_name: str, option_name: str, fmt: str) -> None:
    """Inspect a single-select field ahead of adding an option.

    This command performs NO mutation — it never has. It discovers the
    field, prints its id and the options already on it, and stops, because
    the option-set mutation is destructive by design:
    `UpdateProjectV2FieldInput.singleSelectOptions` overwrites the whole
    option set, so a naive one-option write would delete every other option
    and clear every item value on the field. Use
    `fields set-options --options-file` (backed by
    `update_field_single_select_options`) which submits the complete
    desired list with existing option ids intact, or add the option in the
    GitHub Projects UI."""
    config = load_config()
    proj = get_project_config(config, project_name)

    # Discover fields
    _, fields = get_project_fields(proj["number"])

    target_field = None
    for f in fields:
        if f.get("name", "").lower() == field_name.lower():
            target_field = f
            break

    if not target_field:
        _error(f"Field '{field_name}' not found in project '{project_name}'")
        sys.exit(1)

    print(f"Inspecting option '{option_name}' for field '{field_name}' in '{project_name}'...")
    print(f"Field ID: {target_field['id']}")
    print(f"Existing options: {[o['name'] for o in target_field.get('options', [])]}")
    print("\nNo mutation was performed. A field's option set is overwritten whole by")
    print("UpdateProjectV2FieldInput.singleSelectOptions — adding one option through that")
    print("input would delete every existing option and clear each item's value for the")
    print("field. To add an option safely, submit the COMPLETE desired list (with every")
    print("existing option id preserved) via:")
    print(f"  sdlc_manager.py fields set-options --project {project_name} --field {field_name} \\")
    print("      --options-file <complete-desired-options.json>")
    print(
        f"or in the Projects UI: https://github.com/orgs/{ORG}/projects/{proj['number']}/settings/fields"
    )


def fields_set_options(
    project_name: str, field_name: str, options_file: str, dry_run: bool
) -> None:
    """Replace a field's option set via the identity-preserving helper.

    `options_file` is a JSON array of `{name, color, description?, id?}`
    objects and must be the COMPLETE desired option set — every option
    currently on the field included, retained or renamed options carrying
    their existing id. Validation runs before anything is written; with
    `--dry-run` the command stops after validation and writes nothing."""
    config = load_config()
    proj = get_project_config(config, project_name)

    _, fields = get_project_fields(proj["number"])

    target_field = None
    for f in fields:
        if f.get("name", "").lower() == field_name.lower():
            target_field = f
            break

    if not target_field:
        _error(f"Field '{field_name}' not found in project '{project_name}'")
        sys.exit(1)
    if target_field.get("options") is None or "options" not in target_field:
        _error(
            f"Field '{field_name}' is not a single-select field; option sets are only defined for SINGLE_SELECT"
        )
        sys.exit(1)

    desired = json.loads(Path(options_file).read_text(encoding="utf-8"))

    print(f"Option-set write on field '{field_name}' in '{project_name}'...")
    print(f"Field ID: {target_field['id']}")
    print(f"Existing options: {[o['name'] for o in target_field.get('options', [])]}")
    print(f"Desired options:  {[o.get('name') for o in desired]}")

    if dry_run:
        _validate_option_set_request(desired, target_field.get("options", []))
        print("\nDry run: option set validated — complete list, existing ids preserved.")
        print("No mutation was sent. Re-run without --dry-run to apply.")
        return

    field = update_field_single_select_options(
        target_field["id"], desired, current_options=target_field.get("options", [])
    )
    print("\nOption set updated. Post-write readback:")
    for o in field.get("options", []):
        print(f"  {o.get('id')}  {o.get('name')}  ({o.get('color')})")


def fields_discover(project_name: str, fmt: str) -> None:
    """Alias for board discover-fields."""
    board_discover_fields(project_name, fmt)


# ===========================
# METRICS OPERATIONS
# ===========================


def _get_issue_column_times(org: str, repo: str, number: int) -> list[dict]:
    """Get time spent in each column via timeline events."""

    def _fetch_page(cursor: str | None) -> tuple[list[dict], str | None]:
        data = _graphql(
            QUERY_GET_ISSUE_TIMELINE, {"org": org, "repo": repo, "number": number, "cursor": cursor}
        )
        timeline = data.get("repository", {}).get("issue", {}).get("timelineItems", {})
        page_info = timeline.get("pageInfo", {})
        next_cursor = page_info.get("endCursor") if page_info.get("hasNextPage") else None
        return timeline.get("nodes", []), next_cursor

    all_events = paginate_or_raise(_fetch_page)

    # Calculate time in each column
    transitions = []
    for event in all_events:
        if not event:
            continue
        prev = event.get("previousProjectV2ItemFieldValue", {})
        curr = event.get("projectV2ItemFieldValue", {})
        prev_status = prev.get("name", "") if prev else ""
        curr_status = curr.get("name", "") if curr else ""
        if curr_status:
            transitions.append(
                {
                    "at": event.get("createdAt", ""),
                    "from": prev_status,
                    "to": curr_status,
                }
            )

    return transitions


def metrics_cycle_time(project_name: str, days: int, issue_type: str | None, fmt: str) -> None:
    """Calculate cycle time percentiles using timeline events."""
    config = load_config()
    proj = get_project_config(config, project_name)
    _, items = get_project_items(proj["number"])
    terminal_statuses = set(_terminal_statuses(config, project_name, proj))
    start_statuses = set(_cycle_start_statuses(project_name))

    cycle_times = []

    print(f"Analyzing cycle times for '{proj['name']}' (last {days} days)...")
    print("This may take a moment as we fetch timeline events for each item.\n")

    for item in items:
        status = get_item_status(item)
        if status not in terminal_statuses:
            continue

        content = item.get("content", {})
        labels = [la["name"] for la in content.get("labels", {}).get("nodes", [])]

        if issue_type and issue_type not in labels:
            continue

        repo = content.get("repository", {}).get("name", "")
        number = content.get("number")
        if not repo or not number:
            continue

        try:
            transitions = _get_issue_column_times(ORG, repo, number)
        except Exception:
            continue

        # Find first active-work start and terminal end. Legacy Olympus
        # timeline data may still use In Progress / In Development / Deployed.
        dev_start = None
        done_time = None
        for t in transitions:
            if t["to"] in start_statuses and not dev_start:
                dev_start = datetime.fromisoformat(t["at"].replace("Z", "+00:00"))
            if t["to"] in terminal_statuses:
                done_time = datetime.fromisoformat(t["at"].replace("Z", "+00:00"))

        if dev_start and done_time:
            cycle_days = (done_time - dev_start).total_seconds() / 86400
            cycle_times.append(cycle_days)

    if not cycle_times:
        print("No completed items found in range.")
        return

    cycle_times.sort()
    n = len(cycle_times)
    p50 = cycle_times[int(n * 0.5)]
    p85 = cycle_times[int(n * 0.85)]
    p95 = cycle_times[min(int(n * 0.95), n - 1)]

    targets = {"capability": 5, "enhancement": 2, "defect": 1}
    target = targets.get(issue_type or "")

    if fmt == "json":
        _out({"count": n, "p50": p50, "p85": p85, "p95": p95, "target": target}, fmt)
        return

    print(f"Cycle Time — {proj['name']} ({issue_type or 'all types'})")
    print(f"Sample size: {n} items")
    target_ok = not target or p85 <= target
    print(f"  P50: {p50:.1f} days")
    print(f"  P85: {p85:.1f} days {'OK' if target_ok else 'OVER TARGET'}")
    print(f"  P95: {p95:.1f} days")
    if target:
        print(f"  Target: < {target} days (P85)")


def metrics_throughput(project_name: str, weeks: int, fmt: str) -> None:
    """Show terminal items per week."""
    config = load_config()
    proj = get_project_config(config, project_name)
    _, items = get_project_items(proj["number"])
    terminal_statuses = set(_terminal_statuses(config, project_name, proj))

    from collections import defaultdict

    weekly: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for item in items:
        status = get_item_status(item)
        if status not in terminal_statuses:
            continue

        content = item.get("content", {})
        labels = [la["name"] for la in content.get("labels", {}).get("nodes", [])]
        issue_type = next(
            (la for la in labels if la in ["capability", "enhancement", "defect"]), "other"
        )

        updated = item.get("updatedAt", "")
        if updated:
            dt = datetime.fromisoformat(updated.replace("Z", "+00:00"))
            week_key = dt.strftime("%Y-W%V")
            weekly[week_key][issue_type] += 1

    # Show last N weeks
    all_weeks = sorted(weekly.keys())[-weeks:]

    if fmt == "json":
        _out(
            {
                "project": project_name,
                "weeks": {w: dict(v) for w, v in weekly.items() if w in all_weeks},
            },
            fmt,
        )
        return

    print(f"\nThroughput — {proj['name']} (last {weeks} weeks)")
    print(f"{'Week':15} {'Capabilities':12} {'Enhancements':12} {'Defects':8} {'Total':6}")
    print("-" * 55)
    for week in all_weeks:
        caps = weekly[week].get("capability", 0)
        enhs = weekly[week].get("enhancement", 0)
        defs = weekly[week].get("defect", 0)
        total = sum(weekly[week].values())
        print(f"  {week:13} {caps:12} {enhs:12} {defs:8} {total:6}")


def metrics_wip_age(project_name: str, fmt: str) -> None:
    """Show age of in-progress items."""
    config = load_config()
    proj = get_project_config(config, project_name)
    _, items = get_project_items(proj["number"])

    aged_thresholds = _active_age_thresholds(config, project_name, proj)
    active_cols = list(aged_thresholds.keys())

    print(f"\nWIP Age — {proj['name']}")
    print("=" * 60)

    for col in active_cols:
        col_items = [(i, get_item_age_days(i)) for i in items if get_item_status(i) == col]
        col_items.sort(key=lambda x: x[1], reverse=True)
        threshold = aged_thresholds.get(col, 3)

        print(f"\n### {col}")
        for item, age in col_items:
            content = item.get("content", {})
            repo = content.get("repository", {}).get("name", "?")
            number = content.get("number", "?")
            title = content.get("title", "")[:45]
            flag = " AGING" if age > threshold else ""
            print(f"  - {repo}#{number}: {title} ({age:.0f}d){flag}")


def metrics_column_time(project_name: str, number: int, fmt: str) -> None:
    """Show time spent in each column for a specific item."""
    config = load_config()
    proj = get_project_config(config, project_name)
    _, items = get_project_items(proj["number"])

    # Find item and its repo
    target_item = None
    for item in items:
        if item.get("content", {}).get("number") == number:
            target_item = item
            break

    if not target_item:
        _error(f"Item #{number} not found in '{project_name}'")
        sys.exit(1)

    repo = target_item.get("content", {}).get("repository", {}).get("name", "")
    transitions = _get_issue_column_times(ORG, repo, number)

    print(f"\nColumn Times — {repo}#{number} in '{proj['name']}'")
    print(f"Title: {target_item.get('content', {}).get('title', '')}")
    print("=" * 50)

    if not transitions:
        print("No column transitions recorded.")
        return

    for _i, t in enumerate(transitions):
        print(f"  {t['at'][:10]}: {t['from'] or 'start':25} -> {t['to']}")

    # Calculate durations between transitions
    print("\nTime in each column:")
    for i in range(len(transitions) - 1):
        t1 = datetime.fromisoformat(transitions[i]["at"].replace("Z", "+00:00"))
        t2 = datetime.fromisoformat(transitions[i + 1]["at"].replace("Z", "+00:00"))
        duration_days = (t2 - t1).total_seconds() / 86400
        col = transitions[i]["to"]
        print(f"  {col:25}: {duration_days:.1f} days")


# ===========================
# MILESTONE OPERATIONS
# ===========================


def milestones_create(repo: str, title: str, due_date: str, description: str, fmt: str) -> None:
    """Create a GitHub milestone for an Objective."""
    body = {"title": title, "due_on": f"{due_date}T00:00:00Z"}
    if description:
        body["description"] = description

    try:
        result = _rest_post(f"/repos/{ORG}/{repo}/milestones", body)
        ms_number = result.get("number")
        url = result.get("html_url", "")
        print(f"Created milestone #{ms_number}: '{title}'")
        print(f"   URL: {url}")
        print(f"   Due: {due_date}")
    except Exception as e:
        _error(f"Failed to create milestone: {e}")


def milestones_list(repo: str, state: str, fmt: str) -> None:
    """List milestones in a repo."""
    try:
        milestones = _rest_list_paginated(f"/repos/{ORG}/{repo}/milestones?state={state}")
    except Exception as e:
        _error(f"Failed to list milestones: {e}")
        sys.exit(1)

    if fmt == "json":
        _out(milestones, fmt)
        return

    print(f"\nMilestones in {ORG}/{repo} ({state})")
    print("=" * 50)
    for ms in milestones:
        number = ms.get("number")
        title = ms.get("title", "")
        due = ms.get("due_on", "")[:10] if ms.get("due_on") else "no due date"
        open_count = ms.get("open_issues", 0)
        closed_count = ms.get("closed_issues", 0)
        total = open_count + closed_count
        pct = int(closed_count / total * 100) if total > 0 else 0
        print(f"  #{number}: {title}")
        print(f"    Due: {due} | Progress: {closed_count}/{total} ({pct}%)")


def milestones_progress(repo: str, milestone_num: int, fmt: str) -> None:
    """Show milestone completion progress."""
    try:
        ms = _rest_get(f"/repos/{ORG}/{repo}/milestones/{milestone_num}")
    except Exception as e:
        _error(f"Failed to get milestone: {e}")
        sys.exit(1)

    title = ms.get("title", "")
    open_count = ms.get("open_issues", 0)
    closed_count = ms.get("closed_issues", 0)
    total = open_count + closed_count
    pct = int(closed_count / total * 100) if total > 0 else 0
    due = ms.get("due_on", "")[:10] if ms.get("due_on") else "no due date"

    if fmt == "json":
        _out(
            {
                "title": title,
                "open": open_count,
                "closed": closed_count,
                "total": total,
                "percent": pct,
                "due": due,
            },
            fmt,
        )
        return

    print(f"\nMilestone Progress: {title}")
    print(f"  Due: {due}")
    bar = "X" * (pct // 5) + "." * (20 - pct // 5)
    print(f"  Progress: [{bar}] {pct}% ({closed_count}/{total} capabilities)")

    # Risk assessment
    if due != "no due date":
        due_dt = datetime.fromisoformat(due)
        days_left = (due_dt - datetime.now()).days
        if days_left < 0:
            print(f"  OVERDUE by {abs(days_left)} days")
        elif days_left < 7 and pct < 80:
            print(f"  AT RISK: {days_left} days left, only {pct}% complete")
        else:
            print(f"  {days_left} days until target date")


def milestones_link(repo: str, issue_num: int, milestone_num: int, fmt: str) -> None:
    """Link an issue to a milestone."""
    try:
        _rest_patch(f"/repos/{ORG}/{repo}/issues/{issue_num}", {"milestone": milestone_num})
        print(f"Linked {repo}#{issue_num} to milestone #{milestone_num}")
    except Exception as e:
        _error(f"Failed to link issue to milestone: {e}")


# ===========================
# ROLLOUT OPERATIONS
# ===========================


def rollout_status(team_filter: str | None, fmt: str) -> None:
    """Show rollout status from config."""
    config = load_config()
    status = config.get("legacy_rollout_config", {})
    repos = status.get("repositories", {})
    summary = status.get("summary", {})

    if team_filter:
        repos = {k: v for k, v in repos.items() if v.get("team", "").lower() == team_filter.lower()}

    if fmt == "json":
        _out(status, fmt)
        return

    print("\nSDLC Rollout Status")
    print(f"Last updated: {status.get('last_updated', 'unknown')}")
    print(
        f"Total: {summary.get('total_repos', 0)} repos | "
        f"Complete: {summary.get('completed', 0)} | "
        f"In progress: {summary.get('in_progress', 0)} | "
        f"Pending: {summary.get('pending', 0)}"
    )
    print()

    # Group by tier
    by_tier: dict[int, list[tuple[str, dict]]] = {}
    for repo_name, repo_data in repos.items():
        tier = repo_data.get("tier", 0)
        by_tier.setdefault(tier, []).append((repo_name, repo_data))

    for tier in sorted(by_tier.keys()):
        tier_repos = by_tier[tier]
        print(f"### Tier {tier}")
        for repo_name, repo_data in tier_repos:
            fields = ["labels", "templates", "claude_md", "project"]
            statuses = {f: repo_data.get(f, "unknown") for f in fields}
            complete = all(v == "complete" for v in statuses.values())
            in_progress = any(v == "complete" for v in statuses.values())
            if complete:
                marker = "DONE"
            elif in_progress:
                marker = "WIP"
            else:
                marker = "PENDING"
            team = repo_data.get("team", "")
            print(f"  [{marker}] {repo_name:40} [{team}]")
            if not complete:
                pending_fields = [f for f, v in statuses.items() if v != "complete"]
                print(f"       Pending: {', '.join(pending_fields)}")
        print()


def rollout_gap_analysis(repo: str, fmt: str) -> None:
    """Check what SDLC setup is missing from a repo."""
    config = load_config()
    required_labels = [la["name"] for la in config.get("labels", {}).get("labels", [])]
    template_names = [
        "capability.yml",
        "context-update.yml",
        "defect-fast-track.yml",
        "defect.yml",
        "enhancement.yml",
        "exploration.yml",
    ]

    gaps = []

    # Check labels
    try:
        existing_labels_raw = _rest_list_paginated(f"/repos/{ORG}/{repo}/labels")
        existing_labels = {la["name"] for la in existing_labels_raw}
        missing_labels = [la for la in required_labels if la not in existing_labels]
        if missing_labels:
            gaps.append(
                f"Missing {len(missing_labels)} labels (run: sdlc_manager.py rollout deploy-labels --repo {repo})"
            )
        else:
            gaps.append("All labels present")
    except Exception as e:
        gaps.append(f"Could not check labels: {e}")

    # Check templates
    try:
        existing_templates = _rest_get(f"/repos/{ORG}/{repo}/contents/.github/ISSUE_TEMPLATE")
        existing_template_names = {t["name"] for t in existing_templates}
        missing_templates = [t for t in template_names if t not in existing_template_names]
        if missing_templates:
            gaps.append(f"Missing templates: {', '.join(missing_templates)}")
        else:
            gaps.append("All issue templates present")
    except Exception:
        gaps.append(
            f"Missing .github/ISSUE_TEMPLATE/ directory (run: sdlc_manager.py rollout deploy-templates --repo {repo})"
        )

    # Check project mapping
    projects = get_projects_for_repo(config, repo)
    if projects:
        gaps.append(f"Mapped to project(s): {', '.join(p['name'] for p in projects)}")
    else:
        gaps.append("Not mapped to any project")

    _out(f"\nGap Analysis: {ORG}/{repo}\n" + "\n".join(f"  - {g}" for g in gaps), fmt)


def rollout_deploy_labels(repo: str, fmt: str) -> None:
    """Deploy all SDLC labels to a repo."""
    labels_deploy(repo, fmt)


def rollout_deploy_templates(repo: str, fmt: str) -> None:
    """Copy all SDLC issue templates to target repo."""
    sdlc_path = get_sdlc_path()
    template_dir = sdlc_path / ".github" / "ISSUE_TEMPLATE"

    if not template_dir.exists():
        _error(f"Template directory not found: {template_dir}")
        sys.exit(1)

    templates = list(template_dir.glob("*.yml"))
    results = []

    for template_path in templates:
        with open(template_path) as f:
            content = f.read()

        import base64

        content_b64 = base64.b64encode(content.encode()).decode()

        gh_path = f".github/ISSUE_TEMPLATE/{template_path.name}"
        api_path = f"/repos/{ORG}/{repo}/contents/{gh_path}"

        # Check if file exists to get SHA for update
        sha = None
        try:
            existing = _rest_get(api_path)
            sha = existing.get("sha")
        except Exception:
            pass  # File doesn't exist yet

        body: dict[str, Any] = {
            "message": f"chore: deploy SDLC template {template_path.name}",
            "content": content_b64,
        }
        if sha:
            body["sha"] = sha

        try:
            _rest_put(api_path, body)
            results.append(f"OK: {template_path.name}")
        except Exception as e:
            results.append(f"FAIL: {template_path.name}: {e}")

    print(f"\nDeployed templates to {ORG}/{repo}:")
    for r in results:
        print(f"  {r}")


def rollout_deploy_all(repo: str, fmt: str) -> None:
    """Full deployment: labels + templates."""
    print(f"\n=== Deploying SDLC to {ORG}/{repo} ===\n")
    print("Step 1: Labels")
    rollout_deploy_labels(repo, fmt)
    print("\nStep 2: Templates")
    rollout_deploy_templates(repo, fmt)
    print("\nStep 3: Gap analysis")
    rollout_gap_analysis(repo, fmt)


# NOTE: The `beads` subcommand group + `_bd` shell helper + `beads_*`
# functions were removed in this PR. Beads/Dolt was decommissioned from
# the Mount Olympus coordination layer on 2026-04-26 (see
# infiquetra-sdlc/docs/engineering-journal/narratives/2026-04-26-beads-dolt-removed.md);
# the agent fleet now coordinates via Redis pub/sub (`olympus:*` channels)
# + GitHub Projects v2 + Discord per-card threads.


# ===========================
# FLOW OPERATIONS (Phase C)
# ===========================
# `flow` is a thin operator-facing surface over the GraphQL + REST APIs the
# plugin already uses elsewhere. Commands here are the minimum viable set
# needed to make the blueprint-to-issue workflow executable end-to-end:
#   - set-field          set a single-select project field on a card
#   - field-options      list current options for a project field
#   - discover-project   resolve which project a repo is mapped to
#   - link-sub-issue     wrap the native sub-issue API
#   - verify-label       self-heal missing labels (404 → create; exists → no-op)
#   - validate-card      run the card_validator schema check on an issue body
#   - compile-qa-intake  print a card's QA Directive as a team-hermod intake
#
# #812 correction seam: saga submits Stage/Status through ``flow set-field --correction``.
# The operator CLI without ``--correction`` still sets Initiative / Objective / other
# live fields. No new operation; field name is part of operation, authorization, and
# retry identity. Stage is allowed by name and resolved live like any other field;
# no ``set-field-stage`` op-kind is created. (The older note here said no Stage
# field existed on the live boards. That stopped being true at the board-stage
# migration: all three boards carry one, as the regenerated census records — #1020.)
CORRECTION_FIELDS = frozenset({"Status", "Stage"})


def _canonical_lifecycle_field(field_name: str) -> "str | None":
    """Case-insensitive lookup of ``field_name`` against CORRECTION_FIELDS.

    Returns the canonical field name ("Status" / "Stage") when the caller's
    spelling names a lifecycle field — any case variant does — and None when
    it names any other field. The KTD10 routing rule keys on THIS lookup, not
    on exact membership: GitHub field names that ``_resolve_project_fields``
    match case-insensitively (e.g. ``--field status``) must not slip past the
    constrained cross-board writer onto a single board (Code Review cycle 1,
    F-1).
    """
    folded = field_name.casefold()
    for canonical in CORRECTION_FIELDS:
        if canonical.casefold() == folded:
            return canonical
    return None


def _resolve_project_field(project_name: str, field_name: str) -> dict:
    """Look up a project field by name. Returns the field node (with
    id, name, options if SINGLE_SELECT). Raises RuntimeError if missing."""
    return _resolve_project_fields(project_name, [field_name])[field_name]


def _resolve_project_fields(project_name: str, field_names: list[str]) -> dict[str, dict[str, Any]]:
    """Look up project fields by name with one live discovery query."""
    config = load_config()
    proj = get_project_config(config, project_name)
    project_id, fields = get_project_fields(proj["number"])
    requested = {name.lower(): name for name in field_names}
    resolved: dict[str, dict[str, Any]] = {}
    for field in fields:
        requested_name = requested.get(field.get("name", "").lower())
        if requested_name:
            resolved[requested_name] = {**field, "_project_id": project_id}

    missing = [name for name in field_names if name not in resolved]
    if missing:
        raise RuntimeError(
            f"Field(s) {missing} not found on project '{project_name}'. "
            f"Available fields: {[f.get('name') for f in fields]}. "
            f"If you expected this field to exist (e.g., Initiative or Objective), "
            f"the field-creation runbook is in "
            f"`infiquetra-sdlc/docs/operations/operational-reference.md` "
            f"under 'Initiative/Objective Tracking'."
        )
    return resolved


def flow_field_options(project_name: str, field_name: str, fmt: str) -> None:
    """List the current options for a project single-select field.
    Live discovery — option IDs rotate on rename/recreate; never cache them."""
    field = _resolve_project_field(project_name, field_name)
    options = field.get("options", [])
    if not options:
        _out(
            f"Field '{field_name}' has no options (or is not a SINGLE_SELECT field).",
            fmt,
        )
        return
    if fmt == "json":
        _out([{"id": o["id"], "name": o["name"]} for o in options], fmt)
    else:
        print(f"\nOptions for {project_name}.{field_name}:")
        for o in options:
            print(f"  {o['name']:30s}  (id: {o['id']})")


def assert_correction_field(field_name: str) -> str:
    """Reject a correction set-field that names any field other than Status or Stage."""
    if field_name not in CORRECTION_FIELDS:
        raise RuntimeError(
            f"correction set-field rejects field {field_name!r}; "
            f"allowed: {sorted(CORRECTION_FIELDS)}"
        )
    return field_name


def correction_identity(
    *,
    field_name: str,
    repo: str,
    number: int,
    option_name: str,
) -> dict[str, str]:
    """Field-named operation / authorization / retry identity for a correction write."""
    field_name = assert_correction_field(field_name)
    return {
        "operation": f"set-field:{field_name}",
        "authorization": f"correction-field:{field_name}",
        # Byte-identical to saga's ledger key —
        # ``reversibility_certificate.idempotency_key("set-field-status", repo, number,
        # option_name, field=field_name)``. The two recipes must move together: a retry
        # identity that does not match the ledger key cannot correlate a mission-control
        # write with the saga tick that submitted it, which is the only reason to emit it.
        "retry": f"set-field-status:{repo}#{number}:{field_name}:{option_name}",
    }


def flow_set_field(
    project_name: str,
    repo: str,
    number: int,
    field_name: str,
    option_name: str,
    fmt: str,
    *,
    correction: bool = False,
    reason: str | None = None,
) -> None:
    """Set a single-select field value on a card. Idempotent: re-running
    with the same option produces the same final state.

    ``correction=True`` is the saga submission seam (#812): only Status (and
    Stage by name) are accepted; the field name is carried in the result identity.

    W6 routing (KTD10): any write naming Status or Stage — with or without
    ``--correction`` — IS the constrained cross-board mutation. The field name
    selects the writer, not the flag, because in-process callers (issue-create
    post-step, prepared-issue loop, bulk delegate) never pass ``correction``.
    ``project_name`` is validated as a carrying board, never obeyed as a
    single-board restriction: a single-board Status write is no longer
    possible (R40). Every other field keeps the single-board path unchanged.
    """
    lifecycle_field = _canonical_lifecycle_field(field_name)
    if lifecycle_field is not None:
        # Case variants route too: the canonical name goes into the mutation,
        # so the emitted identity matches saga's ledger key regardless of the
        # caller's spelling (F-1, Code Review cycle 1).
        evidence = _set_lifecycle_field_cross_board(
            repo,
            number,
            lifecycle_field,
            option_name,
            reason=reason,
            requested_project=project_name,
        )
        evidence["action"] = "set-field"
        evidence["correction"] = bool(correction)
        _out(evidence, fmt)
        return
    if correction:
        field_name = assert_correction_field(field_name)
    field = _resolve_project_field(project_name, field_name)
    project_id = field["_project_id"]
    option = _resolve_field_option(project_name, field_name, field, option_name)
    item_by_number = _project_items_by_number(project_name, repo)

    target_item = item_by_number.get(number)
    if not target_item:
        raise RuntimeError(
            f"Issue {repo}#{number} is not on project '{project_name}'. "
            f"Use `sdlc_manager.py board add --repo {repo} --number {number}` first."
        )

    _set_project_field_value(project_id, field, option, target_item)
    if correction:
        _out(
            {
                "action": "set-field",
                "field": field_name,
                "option": option_name,
                "repo": repo,
                "number": number,
                "project": project_name,
                "correction": True,
                "identity": correction_identity(
                    field_name=field_name,
                    repo=repo,
                    number=number,
                    option_name=option_name,
                ),
            },
            fmt,
        )
        return
    _out(f"Set {field_name}='{option_name}' on {repo}#{number} ({project_name})", fmt)


def _resolve_field_option(
    project_name: str,
    field_name: str,
    field: dict[str, Any],
    option_name: str,
) -> dict[str, Any]:
    """Find a single-select option by name with the existing operator hint."""
    options = field.get("options", [])
    option = next(
        (o for o in options if o.get("name", "").lower() == option_name.lower()),
        None,
    )
    if not option:
        raise RuntimeError(
            f"Option '{option_name}' not found on field '{field_name}'. "
            f"Available: {[o['name'] for o in options]}. "
            f"Hint: use `flow field-options --project {project_name} --field {field_name}` "
            f"to see current options."
        )
    return cast(dict[str, Any], option)


def _project_items_by_number(project_name: str, repo: str) -> dict[int, dict[str, Any]]:
    """Index current project items for one repo; callers decide missing-item semantics."""
    config = load_config()
    project_number = get_project_config(config, project_name)["number"]
    _, items = get_project_items(project_number)
    return {
        cast(int, item.get("content", {}).get("number")): cast(dict[str, Any], item)
        for item in items
        if item.get("content", {}).get("repository", {}).get("name") == repo
        and isinstance(item.get("content", {}).get("number"), int)
    }


def _set_project_field_value(
    project_id: str,
    field: dict[str, Any],
    option: dict[str, Any],
    target_item: dict[str, Any],
) -> None:
    _graphql(
        QUERY_SET_FIELD_VALUE,
        {
            "projectId": project_id,
            "itemId": target_item["id"],
            "fieldId": field["id"],
            "optionId": option["id"],
        },
    )


# ===========================
# CONSTRAINED LIFECYCLE-FIELD MUTATION (W6, infiquetra/infiquetra-sdlc#87)
# ===========================
# One mutation writes `Stage` and `Status` — and nothing else (R31) — to EVERY
# board carrying the issue (R40), all-or-none (R67). Board discovery comes from
# the issue's own projectItems (KTD2): the repo→board map deliberately has
# empty `repositories` arrays and cannot answer "which boards carry this".
# Atomicity is apply-then-compensate (KTD3 — Projects v2 has no multi-project
# transaction). An issue whose prior value was unset cannot be restored with
# the set-only primitive below (no clear mutation exists), so that restore is
# a FAILED restore routing into the halt (KTD8). The halt derives from
# `Exception`, not `RuntimeError`: the prepared-issue loop's
# `except RuntimeError` warn-and-continue must NOT absorb a compensation
# failure (R67 — never leave the divergence unreported; W6 must not edit that
# loop — it is W10's custody). No transition-legality check exists anywhere in
# this path and none may be added (R65/R82).


class LifecycleMutationHaltError(Exception):
    """A compensating write failed; halves the boards in disagreement.

    Deliberately NOT a RuntimeError: `main()` gets its own arm for this (a
    non-zero exit with the named divergence, no traceback) and the
    prepared-issue field loop's `except RuntimeError` must not absorb it.
    Carries `board_state` — per-board {board, value} — for machine-readable
    consumption by unattended callers."""

    def __init__(self, message: str, *, board_state: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.board_state = board_state or []


# KTD11: the mutation always records a reason; when the caller supplied none
# the recorded value is this explicit sentinel — never a fabricated
# justification. Saga's deployed writer (`board_progression.py`) passes no
# --reason and must keep working unchanged.
REASON_NOT_SUPPLIED = "reason-not-supplied"


def _lifecycle_field_boards(repo: str, number: int, field_name: str) -> list[dict[str, Any]]:
    """Return one record per board carrying {repo}#{number}.

    Boards are resolved from the issue's own projectItems (KTD2), never from
    the repo→board map. Each record carries the mapping key, project title and
    number, the project-item node id (needed by the write primitive), whether
    the board even has the named field, and the field's current value — read in
    the SAME query that discovers the boards, because that value is what KTD3's
    compensation restores; reading it separately would open a window between
    read and write. `prior_value` is None both when the board has the field but
    no value set (`field_present` True) and when it lacks the field entirely
    (False) — preflight halts on the latter via _resolve_project_field.
    """
    data = _graphql(
        QUERY_GET_LIFECYCLE_FIELD_BOARDS,
        {"org": ORG, "repo": repo, "number": number},
    )
    issue = data.get("repository", {}).get("issue")
    if not isinstance(issue, dict):
        raise RuntimeError(
            f"Could not read back {ORG}/{repo}#{number} project state "
            f"(lifecycle-field board discovery)"
        )

    # GitHub's project.title ("Operations") is not a mapping key; join on the
    # project number to recover the key the config-based resolvers require.
    number_to_key = {
        cast(int, proj.get("number")): key
        for key, proj in load_config().get("project_mappings", {}).get("projects", {}).items()
        if isinstance(proj.get("number"), int)
    }

    records: list[dict[str, Any]] = []
    for item in issue.get("projectItems", {}).get("nodes", []):
        if not isinstance(item, dict):
            continue
        project = item.get("project", {})
        if not isinstance(project, dict):
            continue
        field_present = False
        prior_value = None
        for field_value in item.get("fieldValues", {}).get("nodes", []):
            if not isinstance(field_value, dict):
                continue
            if field_value.get("field", {}).get("name", "").casefold() != field_name.casefold():
                continue
            field_present = True
            value = field_value.get("name")
            if value:
                prior_value = value
        project_number = project.get("number")
        key = number_to_key.get(project_number) if isinstance(project_number, int) else None
        records.append(
            {
                "key": key,
                "title": project.get("title"),
                "project_number": project.get("number"),
                "item_id": item.get("id"),
                "field_present": field_present,
                "prior_value": prior_value,
            }
        )
    # Deterministic write order (lowest project number first); tests inject
    # failures by board position, so the order must not depend on dict order.
    records.sort(key=lambda r: (not isinstance(r["project_number"], int), r["project_number"] or 0))
    return records


def _set_lifecycle_field_cross_board(
    repo: str,
    number: int,
    field_name: str,
    option_name: str,
    *,
    reason: str | None = None,
    requested_project: str | None = None,
) -> dict[str, Any]:
    """The constrained cross-board lifecycle-field mutation (W6).

    Writes `field_name` = `option_name` on EVERY board carrying {repo}#{number}
    (R40), all-or-none (R67): preflight every board first (KTD4 — a missing
    field or option halts before the first write), write them in sequence, and
    on a write failure restore each already-written board's captured prior
    value. A restore that cannot be performed — the prior value was unset and
    no clear primitive exists (KTD8), or the restoring write itself fails —
    raises LifecycleMutationHaltError naming which board holds which value;
    there is no retry (R67). A call whose carrying boards ALREADY disagree on
    the named field halts before the first write (F-7): writing from mixed
    priors would make later compensation report restore-success over a
    divergence it can never fix, so the mutation refuses instead of
    reconcile-or-hide.

    Returns the evidence payload (one record per board); raises RuntimeError
    for ordinary preflight/discovery failures and the halt exception only when
    boards are actually divergent.

    Emits no-ladder semantics by construction (KTD6): nothing here compares the
    target value against the prior value, and no permitted-edge list exists.
    """
    assert_correction_field(field_name)
    recorded_reason = reason if reason else REASON_NOT_SUPPLIED
    identity = correction_identity(
        field_name=field_name, repo=repo, number=number, option_name=option_name
    )

    boards = _lifecycle_field_boards(repo, number, field_name)
    if not boards:
        raise RuntimeError(
            f"Issue {repo}#{number} sits on no project board; {field_name}='{option_name}' "
            f"was written nowhere. This is an explicit no-op, not a success."
        )

    if requested_project is not None:
        carrying = {b["key"] for b in boards if b["key"]}
        if requested_project not in carrying:
            raise RuntimeError(
                f"Board '{requested_project}' does not carry {repo}#{number} "
                f"(carrying boards: {sorted(carrying)}). A lifecycle-field write "
                f"reaches every carrying board, not only the one named."
            )

    # F-7 (Code Review cycle 2): a call that STARTS from already-divergent
    # carrying boards must not write. Its per-board "captured priors" would BE
    # the divergent values, so a later compensation would "succeed" right back
    # into divergence and the halt would hide as an ordinary restore success —
    # exactly what saga's live retry loop (and any operator retry) does after a
    # first-attempt halt. Refuse BEFORE the first write, naming which board
    # holds which value; this is a refusal to write, never a
    # restore-to-consistent outcome. (R42 is untouched: this refuses a WRITE,
    # never a person's hand edit, and W6 never reconciles.)
    divergent = [b for b in boards if b["field_present"] and b["prior_value"] is not None]
    distinct_priors = {b["prior_value"] for b in divergent}
    if len(distinct_priors) > 1:
        board_state = [
            {"board": b["key"], "shows": b["prior_value"] if b["field_present"] else None}
            for b in boards
        ]
        raise LifecycleMutationHaltError(
            f"REFUSING to write {field_name}='{option_name}' to {repo}#{number}: the "
            f"carrying boards ALREADY disagree on {field_name} ("
            + "; ".join(f"{b['key']} shows '{b['prior_value']}'" for b in divergent)
            + "). A write from mixed priors would record each board's divergent "
            "value as its restoration point, so no later compensation could "
            "report truthfully (R67). Raise this divergence to the operator.",
            board_state=board_state,
        )

    # KTD4 — preflight EVERY board before the first write, capturing per board
    # the live field id, target option id, and the prior value's option id (for
    # restoration). Option ids are resolved live, never cached (DECISIONS.md
    # option-id-drift revisit condition).
    preflight: list[dict[str, Any]] = []
    for board in boards:
        key = board["key"]
        if key is None:
            raise RuntimeError(
                f"Board '{board['title']}' (number {board['project_number']}) carries "
                f"{repo}#{number} but is not in project-mappings.json; its "
                f"{field_name} field cannot be resolved"
            )
        try:
            field = _resolve_project_field(key, field_name)
            option = _resolve_field_option(key, field_name, field, option_name)
        except RuntimeError as exc:
            raise RuntimeError(
                f"preflight failed for {repo}#{number} on board '{key}' ('{board['title']}'): {exc}"
            ) from exc
        prior_option_id: str | None = None
        if board["prior_value"] is not None:
            prior_option = next(
                (
                    o
                    for o in field.get("options", [])
                    if o.get("name", "").lower() == board["prior_value"].lower()
                ),
                None,
            )
            # No matching option id means a later restore cannot work; leave
            # prior_option_id None and let any needed restore fail INTO the
            # halt (safe direction, KTD8) rather than fabricating a value.
            prior_option_id = prior_option["id"] if prior_option else None
        preflight.append(
            {
                **board,
                "field": field,
                "target_option_id": option["id"],
                "prior_option_id": prior_option_id,
            }
        )

    # Write phase — apply-then-compensate (KTD3).
    written: list[dict[str, Any]] = []
    try:
        for entry in preflight:
            _set_project_field_value(
                entry["field"]["_project_id"],
                entry["field"],
                {"id": entry["target_option_id"]},
                {"id": entry["item_id"]},
            )
            written.append(entry)
    except Exception as write_exc:
        unrestored: list[dict[str, Any]] = []
        restored: list[str] = []
        for entry in written:
            new_value = option_name
            prior_shown = entry["prior_value"]
            if entry["prior_option_id"] is None:
                # KTD8: the board carried no prior value (or the prior option no
                # longer resolves), and no clear mutation exists — the board
                # cannot be put back. Report it, never silently leave it.
                unrestored.append(
                    {
                        "board": entry["key"],
                        "held_value": new_value,
                        "reason": (
                            "board's prior value was unset"
                            if prior_shown is None
                            else f"prior option '{prior_shown}' no longer resolvable"
                        ),
                    }
                )
                continue
            try:
                _set_project_field_value(
                    entry["field"]["_project_id"],
                    entry["field"],
                    {"id": entry["prior_option_id"]},
                    {"id": entry["item_id"]},
                )
                restored.append(entry["key"])
            except Exception as restore_exc:
                unrestored.append(
                    {
                        "board": entry["key"],
                        "held_value": new_value,
                        "reason": f"restore failed: {restore_exc}",
                    }
                )
        if unrestored:
            divergent_boards = {d["board"] for d in unrestored}
            board_state = [
                {
                    "board": entry["key"],
                    "shows": (
                        option_name if entry["key"] in divergent_boards else entry["prior_value"]
                    ),
                }
                for entry in preflight
            ]
            raise LifecycleMutationHaltError(
                f"COMPENSATION FAILED writing {field_name}='{option_name}' to "
                f"{repo}#{number}. {len(unrestored)} already-written board(s) could "
                f"not be restored: "
                + "; ".join(
                    f"{d['board']} still shows '{d['held_value']}' ({d['reason']})"
                    for d in unrestored
                )
                + f". Restored OK: {restored or 'none'}. Board state now: "
                + "; ".join(f"{s['board']} shows '{s['shows']}'" for s in board_state)
                + ". Halting WITHOUT retry — raise this divergence to the operator.",
                board_state=board_state,
            ) from write_exc
        # The failed write is the first board that raised — the entry after the
        # last successful one. Naming the last SUCCESSFUL board here pointed
        # the operator at a board that had already been restored (F-3, Code
        # Review cycle 1); `written` empty names the FIRST board.
        failed_board = preflight[len(written)]["key"]
        raise RuntimeError(
            f"write of {field_name}='{option_name}' to {repo}#{number} failed "
            f"on board '{failed_board}': {write_exc}. All "
            f"{len(written)} already-written board(s) were restored to their "
            f"prior values."
        ) from write_exc

    return {
        "field": field_name,
        "option": option_name,
        "repo": repo,
        "number": number,
        "reason": recorded_reason,
        "identity": identity,
        "boards": [
            {
                "project": entry["key"],
                "project_title": entry["title"],
                "project_number": entry["project_number"],
                "item_id": entry["item_id"],
                "prior_value": entry["prior_value"],
                "new_value": option_name,
                "reason": recorded_reason,
                "outcome": "written",
            }
            for entry in preflight
        ],
    }


def flow_set_field_bulk(
    project_name: str,
    repo: str,
    numbers: list[int],
    field_name: str,
    option_name: str,
    fmt: str,
) -> None:
    """Set one single-select field value across multiple cards in one discovery pass."""
    flow_set_fields_bulk(project_name, repo, numbers, [(field_name, option_name)], fmt)


def flow_set_fields_bulk(
    project_name: str,
    repo: str,
    numbers: list[int],
    assignments: list[tuple[str, str]],
    fmt: str,
    *,
    correction: bool = False,
    reason: str | None = None,
) -> None:
    """Set one or more single-select fields across multiple cards in one discovery pass.

    ``correction=True`` applies the same #812 restriction the single-card path applies:
    only Status (and Stage by name) may be written, and the result is marked as a
    correction carrying the per-assignment identity. Enforcing it HERE rather than only in
    ``main()`` means an in-process caller cannot reach a wider field set than the CLI can.

    W6 routing (KTD10): every Status/Stage assignment — with or without
    ``correction`` — routes per issue through ``_set_lifecycle_field_cross_board``,
    so ``--numbers`` and repeated ``--field`` cannot reach the old single-board
    path either. Atomicity is PER ISSUE, not per invocation: each number is an
    independent all-or-none cross-board write, and a failure on the third issue
    does not roll back the first two (the end-of-run ``failed`` report stays the
    per-invocation result). A LifecycleMutationHaltError propagates — it is
    never downgraded to a ``failed`` row.
    """
    if not numbers:
        raise RuntimeError("numbers cannot be empty")
    if not assignments:
        raise RuntimeError("field assignments cannot be empty")
    if correction:
        for field_name, _option in assignments:
            # Case variants canonicalize like the single-card path does (F-1):
            # the correction restriction and the routing rule see the same
            # canonical field name.
            canonical = _canonical_lifecycle_field(field_name)
            assert_correction_field(canonical if canonical is not None else field_name)

    # KTD10: lifecycle assignments go cross-board per issue; everything else
    # keeps the existing single-board path with its one shared discovery pass.
    # Case-insensitive: `--field status` is a lifecycle assignment (F-1).
    lifecycle_assignments: list[tuple[str, str]] = []
    other_assignments: list[tuple[str, str]] = []
    for field_name, option_name in assignments:
        canonical = _canonical_lifecycle_field(field_name)
        if canonical is not None:
            lifecycle_assignments.append((canonical, option_name))
        else:
            other_assignments.append((field_name, option_name))

    updated: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    for number in numbers:
        for field_name, option_name in lifecycle_assignments:
            try:
                _set_lifecycle_field_cross_board(
                    repo,
                    number,
                    field_name,
                    option_name,
                    reason=reason,
                    requested_project=project_name,
                )
                updated.append(
                    {"repo": repo, "number": number, "field": field_name, "option": option_name}
                )
            except LifecycleMutationHaltError:
                raise
            except RuntimeError as exc:
                failed.append(
                    {
                        "repo": repo,
                        "number": number,
                        "field": field_name,
                        "option": option_name,
                        "error": str(exc),
                    }
                )

    if other_assignments:
        field_names = [field_name for field_name, _ in other_assignments]
        fields = _resolve_project_fields(project_name, field_names)
        resolved_assignments = [
            (
                field_name,
                option_name,
                fields[field_name],
                _resolve_field_option(project_name, field_name, fields[field_name], option_name),
            )
            for field_name, option_name in other_assignments
        ]
        item_by_number = _project_items_by_number(project_name, repo)

        for number in numbers:
            target_item = item_by_number.get(number)
            if not target_item:
                failed.append(
                    {
                        "repo": repo,
                        "number": number,
                        "error": (
                            f"Issue {repo}#{number} is not on project '{project_name}'. "
                            f"Use `sdlc_manager.py board add --repo {repo} --number {number}` first."
                        ),
                    }
                )
                continue
            for field_name, option_name, field, option in resolved_assignments:
                try:
                    _set_project_field_value(field["_project_id"], field, option, target_item)
                except RuntimeError as exc:
                    failed.append(
                        {
                            "repo": repo,
                            "number": number,
                            "field": field_name,
                            "option": option_name,
                            "error": str(exc),
                        }
                    )
                    continue
                updated.append(
                    {
                        "repo": repo,
                        "number": number,
                        "field": field_name,
                        "option": option_name,
                    }
                )

    result: dict[str, Any] = {
        "action": "set-field",
        "project": project_name,
        "repo": repo,
        "assignments": [
            {"field": field_name, "option": option_name} for field_name, option_name in assignments
        ],
        "updated": updated,
        "failed": failed,
    }
    if correction:
        # A correction reported as an ordinary bulk write is indistinguishable from an
        # operator Initiative/Objective write in the output stream. Mark it and carry the
        # same identity block the single-card path emits, once per (card, assignment).
        result["correction"] = True
        # Built from ``updated``, not from ``numbers x assignments``: an identity block is a
        # claim that a write happened under that identity, so a card that landed in ``failed``
        # must not appear here. Reporting a requested-but-unwritten identity is the same class
        # of defect as reporting a correction as an ordinary write.
        result["identity"] = [
            correction_identity(
                field_name=row["field"],
                repo=row["repo"],
                number=row["number"],
                option_name=row["option"],
            )
            for row in updated
        ]
    _out(result, fmt)
    if failed:
        raise RuntimeError(
            f"flow set-field failed for {len(failed)} of "
            f"{len(numbers) * len(assignments)} field update(s); see results above"
        )


def flow_discover_project(repo: str, fmt: str) -> None:
    """Resolve which project(s) a repo is mapped to via project-mappings.json.
    Returns a list of {name, number} entries; empty list if unmapped."""
    config = load_config()
    projects = get_projects_for_repo(config, repo)
    if not projects:
        mappings = config.get("project_mappings", {})
        excluded = mappings.get("excluded_repositories", [])
        if repo in excluded:
            _out(f"Repo '{repo}' is in excluded_repositories.", fmt)
        else:
            _out(f"Repo '{repo}' is not mapped to any project.", fmt)
        return
    if fmt == "json":
        _out([{"name": p["name"], "number": p["number"]} for p in projects], fmt)
    else:
        print(f"\n{repo} maps to:")
        for p in projects:
            print(f"  - {p['name']} (#{p['number']})")


def _load_live_mimir_coverage(repo: str) -> dict[str, Any]:
    """Read and validate Team Mimir's exact repository admission from GitHub main."""
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError(
            "PyYAML is required for Team Mimir coverage validation; no mutation performed"
        ) from exc

    encoded = _gh(
        [
            "api",
            f"repos/{ORG}/{MIMIR_COVERAGE_REPO}/contents/{MIMIR_COVERAGE_PATH}?ref=main",
            "--jq",
            ".content",
        ]
    )
    try:
        document = yaml.safe_load(base64.b64decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise RuntimeError("Team Mimir coverage is unreadable; no mutation performed") from exc

    if not isinstance(document, dict) or not isinstance(document.get("repository_coverage"), dict):
        raise RuntimeError("Team Mimir coverage has an invalid root; no mutation performed")
    coverage = cast(dict[str, Any], document["repository_coverage"])
    if coverage.get("schema_version") != 1:
        raise RuntimeError("Team Mimir coverage schema is unsupported; no mutation performed")
    if coverage.get("policy_version") != "repository-coverage/v1":
        raise RuntimeError("Team Mimir coverage policy is unsupported; no mutation performed")
    if coverage.get("default_disposition") != "quarantine":
        raise RuntimeError("Team Mimir coverage is not fail-closed; no mutation performed")

    full_repo = f"{ORG}/{repo}"
    entries = coverage.get("repositories")
    if not isinstance(entries, list):
        raise RuntimeError("Team Mimir coverage repository list is invalid; no mutation performed")
    matches = [
        entry
        for entry in entries
        if isinstance(entry, dict) and entry.get("repository") == full_repo
    ]
    if len(matches) != 1:
        raise RuntimeError(
            f"Repository {full_repo} is not uniquely covered by Team Mimir; no mutation performed"
        )
    entry = cast(dict[str, Any], matches[0])
    events = entry.get("events")
    if entry.get("state") != "active" or not isinstance(events, list) or "issues" not in events:
        raise RuntimeError(
            f"Repository {full_repo} is not active for Team Mimir issue intake; no mutation performed"
        )
    if not isinstance(entry.get("route"), str) or not entry["route"]:
        raise RuntimeError(f"Repository {full_repo} has no Team Mimir route; no mutation performed")
    return {
        "policy_version": coverage.get("policy_version"),
        "repository": full_repo,
        "route": entry["route"],
    }


def _mimir_objective_fields(repo: str, number: int) -> list[dict[str, Any]]:
    """Return live Objective values on every project card carrying the issue."""
    data = _graphql(
        QUERY_GET_MIMIR_OBJECTIVE_FIELDS,
        {"org": ORG, "repo": repo, "number": number},
    )
    issue = data.get("repository", {}).get("issue")
    if not isinstance(issue, dict):
        raise RuntimeError(f"Could not read back {ORG}/{repo}#{number} project state")

    result: list[dict[str, Any]] = []
    for item in issue.get("projectItems", {}).get("nodes", []):
        if not isinstance(item, dict):
            continue
        project = item.get("project", {})
        for field_value in item.get("fieldValues", {}).get("nodes", []):
            if not isinstance(field_value, dict):
                continue
            if field_value.get("field", {}).get("name") != "Objective":
                continue
            value = field_value.get("name")
            if value:
                result.append(
                    {
                        "project": project.get("title"),
                        "project_number": project.get("number"),
                        "value": value,
                    }
                )
    return result


def flow_assign_mimir(repo: str, number: int, fmt: str) -> None:
    """Apply the existing Mimir intake label after live, fail-closed preflight."""
    coverage = _load_live_mimir_coverage(repo)
    issue_path = f"repos/{ORG}/{repo}/issues/{number}"
    issue = _rest_get(issue_path)
    if not isinstance(issue, dict) or issue.get("pull_request"):
        raise RuntimeError(f"{ORG}/{repo}#{number} is not an issue; no mutation performed")
    if issue.get("state") != "open":
        raise RuntimeError(f"{ORG}/{repo}#{number} is not open; no mutation performed")

    actor = _fetch_gh_login()
    if not actor:
        raise RuntimeError("Current GitHub principal could not be verified; no mutation performed")
    try:
        authority = _rest_get(
            f"repos/{ORG}/{repo}/collaborators/{quote(actor, safe='')}/permission"
        )
    except ApiNotFoundError as exc:
        raise RuntimeError(
            f"GitHub principal {actor} has no verified authority on {ORG}/{repo}; "
            "no mutation performed"
        ) from exc
    if not isinstance(authority, dict):
        raise RuntimeError(
            f"GitHub authority for {actor} on {ORG}/{repo} was unreadable; no mutation performed"
        )
    # `role_name` may be an organization-defined custom role. GitHub's
    # standardized `permission` is the effective base role we can compare
    # against the command's closed authorization vocabulary.
    role = authority.get("permission") or authority.get("role_name")
    if role not in MIMIR_AUTHORIZED_ROLES:
        raise RuntimeError(
            f"GitHub principal {actor} has insufficient authority ({role!r}) on {ORG}/{repo}; "
            "no mutation performed"
        )

    try:
        _rest_get(f"repos/{ORG}/{repo}/labels/{quote(MIMIR_INTAKE_LABEL, safe='')}")
    except ApiNotFoundError as exc:
        raise RuntimeError(
            f"Required trigger label {MIMIR_INTAKE_LABEL!r} is missing from {ORG}/{repo}; "
            "no mutation performed"
        ) from exc

    labels = {
        label.get("name")
        for label in issue.get("labels", [])
        if isinstance(label, dict) and isinstance(label.get("name"), str)
    }
    trigger_state = "already-triggered"
    if MIMIR_INTAKE_LABEL not in labels:
        _rest_post(f"{issue_path}/labels", {"labels": [MIMIR_INTAKE_LABEL]})
        trigger_state = "applied"

    readback = _rest_get(issue_path)
    if not isinstance(readback, dict):
        raise RuntimeError(f"Could not read back {ORG}/{repo}#{number}; refusing success")
    readback_labels = {
        label.get("name")
        for label in readback.get("labels", [])
        if isinstance(label, dict) and isinstance(label.get("name"), str)
    }
    if MIMIR_INTAKE_LABEL not in readback_labels:
        raise RuntimeError(
            f"{MIMIR_INTAKE_LABEL!r} was not present in issue readback; refusing success"
        )

    _out(
        {
            "action": "assign-mimir",
            "issue_url": readback.get("html_url"),
            "repository": coverage["repository"],
            "number": number,
            "trigger": {"label": MIMIR_INTAKE_LABEL, "state": trigger_state},
            "coverage": coverage,
            "objective_fields": _mimir_objective_fields(repo, number),
            "expected_team_mimir_route": coverage["route"],
            "actor": actor,
            "authority": role,
        },
        fmt,
    )


# ===========================
# ISSUE WRITE VERBS (U3 — #279)
# ===========================


def issue_close(repo: str, number: int, fmt: str = "text") -> None:
    """Close a GitHub issue. Idempotent: re-closing an already-closed issue succeeds."""
    _rest_patch(f"repos/{ORG}/{repo}/issues/{number}", {"state": "closed"})
    _out({"action": "closed", "repo": repo, "number": number}, fmt)


def issue_reopen(repo: str, number: int, fmt: str = "text") -> None:
    """Reopen a closed GitHub issue. Idempotent: re-opening an open issue succeeds."""
    _rest_patch(f"repos/{ORG}/{repo}/issues/{number}", {"state": "open"})
    _out({"action": "reopened", "repo": repo, "number": number}, fmt)


def issue_comment(repo: str, number: int, body: str, fmt: str = "text") -> None:
    """Post a comment on a GitHub issue. Plain POST — consumer's idempotency ledger
    (KTD4) ensures one comment per meaningful transition; this verb just posts."""
    result = _rest_post(f"repos/{ORG}/{repo}/issues/{number}/comments", {"body": body})
    _out(
        {"action": "commented", "repo": repo, "number": number, "comment_id": result.get("id")}, fmt
    )


def issue_label_add(repo: str, number: int, label: str, fmt: str = "text") -> None:
    """Add a label to a GitHub issue. Idempotent: GitHub no-ops if the label is
    already present (returns 200)."""
    _rest_post(f"repos/{ORG}/{repo}/issues/{number}/labels", {"labels": [label]})
    _out({"action": "label_added", "repo": repo, "number": number, "label": label}, fmt)


def issue_label_remove(repo: str, number: int, label: str, fmt: str = "text") -> None:
    """Remove a label from a GitHub issue. Idempotent: treats 404 (label already
    absent) as success; lets other errors propagate for the U4 retry path.

    The label is URL-encoded into the path — label names routinely contain spaces (``good first
    issue``) or ``/``, which would otherwise yield a malformed/mis-targeted path. Note the 404 catch
    is deliberately broad (a 404 from a wrong issue/repo is also treated as no-op) — a documented
    idempotency tradeoff; distinguishing the causes would need an extra existence probe.
    """
    from urllib.parse import quote

    label_seg = quote(label, safe="")
    try:
        _rest_delete(f"repos/{ORG}/{repo}/issues/{number}/labels/{label_seg}")
    except ApiNotFoundError:
        # Label was already absent — idempotent success.
        _out({"action": "label_remove_noop", "repo": repo, "number": number, "label": label}, fmt)
        return
    _out({"action": "label_removed", "repo": repo, "number": number, "label": label}, fmt)


def flow_link_sub_issue(
    parent_repo: str,
    parent_number: int,
    child_repo: str,
    child_number: int,
    fmt: str,
) -> None:
    """Link child as a native GitHub sub-issue of parent. Uses the REST
    sub-issues API. Cross-repo supported. Idempotent — re-POST returns
    HTTP 422 with 'already exists' which we treat as success."""
    # Look up child's database ID (the sub-issues API uses db_id, not node id)
    try:
        child_data = _rest_get(f"repos/{ORG}/{child_repo}/issues/{child_number}")
    except RuntimeError as e:
        raise RuntimeError(f"Could not fetch child {child_repo}#{child_number}: {e}") from e
    child_db_id = child_data.get("id")
    if not isinstance(child_db_id, int):
        raise RuntimeError(
            f"Child {child_repo}#{child_number} returned no integer 'id'; "
            f"got {child_db_id!r}. Cannot link."
        )

    # Validate parent exists + is an issue (not a PR)
    try:
        parent_data = _rest_get(f"repos/{ORG}/{parent_repo}/issues/{parent_number}")
    except RuntimeError as e:
        raise RuntimeError(f"Could not fetch parent {parent_repo}#{parent_number}: {e}") from e
    if "pull_request" in parent_data:
        raise RuntimeError(
            f"Parent {parent_repo}#{parent_number} is a PR, not an issue. "
            f"Sub-issues require an issue parent."
        )

    # POST the link. Endpoint is /repos/{owner}/{repo}/issues/{N}/sub_issues
    # with body {"sub_issue_id": <child_db_id>}. Idempotent on duplicate.
    try:
        _rest_post(
            f"repos/{ORG}/{parent_repo}/issues/{parent_number}/sub_issues",
            {"sub_issue_id": child_db_id},
        )
        _out(
            f"Linked {child_repo}#{child_number} as sub-issue of {parent_repo}#{parent_number}",
            fmt,
        )
    except ApiAlreadyExistsError:
        # Idempotency: 422 with a duplicate-resource hint = already linked.
        # Treat as success.
        _out(
            f"Already linked: {child_repo}#{child_number} is already a "
            f"sub-issue of {parent_repo}#{parent_number} (idempotent re-run).",
            fmt,
        )


def flow_unlink_sub_issue(
    parent_repo: str,
    parent_number: int,
    child_repo: str,
    child_number: int,
    fmt: str,
) -> None:
    """Remove a native sub-issue relationship without closing either issue.

    Both issues are fetched first so a 404 from DELETE can safely mean the
    relationship is already absent rather than a typo in the repo or number.
    """
    try:
        child_data = _rest_get(f"repos/{ORG}/{child_repo}/issues/{child_number}")
    except RuntimeError as e:
        raise RuntimeError(f"Could not fetch child {child_repo}#{child_number}: {e}") from e
    child_db_id = child_data.get("id")
    if not isinstance(child_db_id, int):
        raise RuntimeError(
            f"Child {child_repo}#{child_number} returned no integer 'id'; "
            f"got {child_db_id!r}. Cannot unlink."
        )

    try:
        parent_data = _rest_get(f"repos/{ORG}/{parent_repo}/issues/{parent_number}")
    except RuntimeError as e:
        raise RuntimeError(f"Could not fetch parent {parent_repo}#{parent_number}: {e}") from e
    if "pull_request" in parent_data:
        raise RuntimeError(
            f"Parent {parent_repo}#{parent_number} is a PR, not an issue. "
            f"Sub-issues require an issue parent."
        )

    try:
        _rest_delete(
            f"repos/{ORG}/{parent_repo}/issues/{parent_number}/sub_issue",
            {"sub_issue_id": child_db_id},
        )
    except ApiNotFoundError:
        _out(
            f"Already unlinked: {child_repo}#{child_number} is not a "
            f"sub-issue of {parent_repo}#{parent_number} (idempotent re-run).",
            fmt,
        )
        return

    _out(
        f"Unlinked {child_repo}#{child_number} from {parent_repo}#{parent_number}",
        fmt,
    )


def flow_verify_label(
    repo: str,
    name: str,
    color: str | None,
    description: str | None,
    fmt: str,
) -> None:
    """Self-healing label create. If the label exists on the repo, no-op.
    If 404, create with given color + description. Auth/rate-limit/server
    errors propagate as their typed exceptions — NOT silently treated as
    missing (which would create labels under the wrong auth context)."""
    # Probe for existence. The try/except/else makes the two-branch nature
    # explicit: success (label exists) vs ApiNotFoundError (need to create).
    # Other typed exceptions (ApiAuthError, ApiRateLimitedError, generic
    # GhApiError) propagate to the caller.
    try:
        _gh(["api", f"repos/{ORG}/{repo}/labels/{name}"])
    except ApiNotFoundError:
        pass  # fall through to create
    else:
        _out(f"Label '{name}' already exists on {ORG}/{repo} (no-op).", fmt)
        return

    _out(_create_missing_label(repo, name, color, description), fmt)


def _create_missing_label(repo: str, name: str, color: str | None, description: str | None) -> str:
    body: dict[str, str] = {"name": name}
    if color:
        body["color"] = color.lstrip("#")  # GH API rejects leading '#'
    if description:
        body["description"] = description
    try:
        _rest_post(f"repos/{ORG}/{repo}/labels", body)
    except ApiAlreadyExistsError:
        # Race: another process created the label between our probe and POST.
        # Idempotency contract — treat as success.
        return f"Label '{name}' was just created (race detected; treating as no-op)."
    return f"Created label '{name}' on {ORG}/{repo}."


# ===========================
# REPAIR WINDOW (#1000, schema decision E9)
# ===========================
# The schema's `work_hierarchy...own_verification_failed.repair_window_encoding`
# block declares how a card's own-verification-failed window is durably encoded:
# a LABEL (`marker_kind: "label"`, `marker: "repair-window"`), whose definition
# lives in the SDLC labels config (`marker_source: "config/labels.json"`). The
# verb reads that declaration rather than hardcoding the encoding, and refuses
# schemas old enough to lack the block — a repair window is never guessed from
# a Status (decision E1 retired every project-field encoding of Risk; the
# marker is likewise never a GraphQL project-field write).
_REPAIR_WINDOW_MARKER_PATH = (
    "work_hierarchy",
    "parent_stage_derivation",
    "parent_outcome_state",
    "own_verification_failed",
    "repair_window_encoding",
)


def _repair_window_marker(schema: dict[str, Any]) -> dict[str, Any] | None:
    """Read the schema's repair-window marker block (None when absent/too shallow)."""
    cursor: Any = schema
    for key in _REPAIR_WINDOW_MARKER_PATH:
        if not isinstance(cursor, dict):
            return None
        cursor = cursor.get(key)
    return cursor if isinstance(cursor, dict) else None


def flow_repair_window(
    repo: str,
    number: int,
    action: str,
    citation: str | None,
    fmt: str = "text",
) -> None:
    """Open or close a repair window on a card (#1000).

    The window is the schema-declared `repair-window` LABEL on the card plus a
    comment citing the test result that justifies the transition — never a
    GraphQL project-field write.

    - ``open``: adds the marker label and posts the FAILING result. Idempotent:
      a card already carrying the label is a no-op (no second comment).
    - ``close``: removes the marker label and posts the PASSING result.
      Idempotent: a card without the label is a no-op.

    Refusals, both BEFORE any network call:

    - ``citation`` missing or blank. The schema's events require citing the
      failing result (open) / passing result (close) verbatim; an uncited
      window transition is unauditable and is refused.
    - the schema does not declare a ``marker_kind: "label"`` marker with a
      non-empty ``marker`` (schema too old), OR it declares a ``marker_source``
      whose labels config does not define the marker. The encoding must be
      resolvable from its declared source — never invented at write time.
    """
    if action not in ("open", "close"):
        raise RuntimeError(f"flow repair-window action must be 'open' or 'close', not {action!r}")
    if not citation or not citation.strip():
        raise RuntimeError(
            "flow repair-window requires a --citation carrying the test result "
            f"that justifies the {action}: the failing result on open, the "
            "passing result on close. Refusing to transition a repair window "
            "without its citation."
        )

    config = load_config()
    marker_block = _repair_window_marker(config.get("sdlc_schema") or {})
    if (
        not marker_block
        or marker_block.get("marker_kind") != "label"
        or not marker_block.get("marker")
    ):
        raise RuntimeError(
            "vendored SDLC schema does not declare a repair-window marker "
            f"({'.'.join(_REPAIR_WINDOW_MARKER_PATH)} with marker_kind 'label' "
            "and a non-empty marker); this schema is too old to encode repair "
            "windows — update the vendored schema rather than guessing the "
            "encoding"
        )
    marker_name = str(marker_block["marker"])

    # Resolve the marker's definition from its declared source so the label can
    # be self-healed with its canonical color/description. An unresolvable
    # definition is a refusal — never write a marker label from thin air.
    color: str | None = None
    description: str | None = None
    source = marker_block.get("marker_source")
    if source:
        definition = None
        labels_config = config.get("labels")
        if isinstance(labels_config, dict):
            entries = labels_config.get("labels", [])
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict) and entry.get("name") == marker_name:
                        definition = entry
                        break
        if definition is None:
            raise RuntimeError(
                f"schema declares the {marker_name!r} repair-window marker with "
                f"marker_source {source!r}, but that labels config does not "
                f"define {marker_name!r}; re-sync the SDLC labels source before "
                "transitioning repair windows"
            )
        color = definition.get("color")
        description = definition.get("description")

    present = _get_item_labels(repo, number)
    if action == "open":
        if marker_name in present:
            _out(
                {
                    "action": "repair_window_noop",
                    "window": "open",
                    "repo": repo,
                    "number": number,
                    "marker": marker_name,
                },
                fmt,
            )
            return
        if source:
            flow_verify_label(repo, marker_name, color, description, fmt)
        issue_label_add(repo, number, marker_name)
        issue_comment(
            repo,
            number,
            "Repair window OPENED: this card's own verification failed, so the "
            f"`{marker_name}` label is now present. The window stays open exactly "
            "while repairs run — consumers read the marker, they never re-derive "
            "the boolean from a Status.\n\nFailing result citation:\n\n```\n"
            f"{citation.strip()}\n```\n\nClose the window only when a later "
            "deployed version passes every prescribed scenario:\n"
            f"`flow repair-window --repo {repo} --number {number} --action close "
            '--citation "<passing result>"`',
        )
        _out(
            {
                "action": "repair_window_opened",
                "repo": repo,
                "number": number,
                "marker": marker_name,
            },
            fmt,
        )
    else:
        if marker_name not in present:
            _out(
                {
                    "action": "repair_window_noop",
                    "window": "close",
                    "repo": repo,
                    "number": number,
                    "marker": marker_name,
                },
                fmt,
            )
            return
        issue_label_remove(repo, number, marker_name)
        issue_comment(
            repo,
            number,
            "Repair window CLOSED: a later deployed version passed every "
            f"prescribed scenario, so the `{marker_name}` label is removed.\n\n"
            "Passing result citation:\n\n```\n"
            f"{citation.strip()}\n```",
        )
        _out(
            {
                "action": "repair_window_closed",
                "repo": repo,
                "number": number,
                "marker": marker_name,
            },
            fmt,
        )


# ===========================
# CARD VALIDATOR (generated-data-backed pre-flight, mirrors home-lab card_validator.py)
# ===========================
# Pre-flight-checks an issue body before plan-review fires. This is the
# ALGORITHM (control flow) only — its DATA (the 6 required H3 headers, the
# regexes, the placeholder set) is GENERATED in infiquetra-sdlc
# (`tools/docs/gen_issue_contract.py` from the `issue_fields` block of
# `config/sdlc-schema.json`) and VENDORED here as
# `config/generated/issue_contract_shim.py` (carried with a pinned SHA256 + a
# consumer-side parity gate). When the contract changes, the shim DATA is
# re-vendored from sdlc and this algorithm is left untouched (KTD2). The shim is
# shaped as a drop-in: it carries `REQUIRED_H3_HEADERS` / `OPTIONAL_H3_HEADERS`
# and the named regex source strings (`HEADER_RE_PATTERN` / `CHECKLIST_RE_PATTERN`
# / `CODE_BLOCK_RE_PATTERN` / `PATH_LINE_RE_PATTERN`) + a LOWERCASED
# `PLACEHOLDER_LINES` set (the shim compares `ln.lower() in _PLACEHOLDER_LINES`).
#
# Import mechanism: load the vendored shim BY PATH relative to this file
# (`__file__`-relative), so it resolves whether `sdlc_manager` is imported as a
# top-level module in the test suite (tests put `scripts/` on sys.path) OR run
# directly as the CLI. Loading by path means resolution does NOT depend on
# `config/generated/` being on sys.path or being an importable package.
_SHIM_DATA_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "generated" / "issue_contract_shim.py"
)
_CONTRACT_DATA_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "generated" / "issue_contract_data.py"
)
_shim_spec = importlib.util.spec_from_file_location("issue_contract_shim", _SHIM_DATA_PATH)
if _shim_spec is None or _shim_spec.loader is None:  # pragma: no cover - defensive
    raise ImportError(f"vendored issue-contract shim not loadable at {_SHIM_DATA_PATH}")
_shim = importlib.util.module_from_spec(_shim_spec)
_shim_spec.loader.exec_module(_shim)
_contract_spec = importlib.util.spec_from_file_location("issue_contract_data", _CONTRACT_DATA_PATH)
if _contract_spec is None or _contract_spec.loader is None:  # pragma: no cover - defensive
    raise ImportError(f"vendored issue-contract data not loadable at {_CONTRACT_DATA_PATH}")
_contract = importlib.util.module_from_spec(_contract_spec)
_contract_spec.loader.exec_module(_contract)

# DATA imported from the vendored shim (NOT hand-maintained here). A named regex
# group is also positional group 1, so `HEADER_RE_PATTERN`'s `(?P<label>...)` is
# a drop-in for the prior `m.group(1)` extraction in `_split_sections` below.
_REQUIRED_H3_HEADERS = _shim.REQUIRED_H3_HEADERS
_OPTIONAL_H3_HEADERS = _shim.OPTIONAL_H3_HEADERS
_CONTRACT_FIELD_HEADERS = _contract.FIELD_HEADERS
_CONTRACT_REQUIRED_MATRIX = _contract.REQUIRED_MATRIX
_CONTRACT_AUTO_FIELDS = frozenset(_CONTRACT_REQUIRED_MATRIX.get("auto_populated_fields", ()))
_HEADER_RE = re.compile(_shim.HEADER_RE_PATTERN, re.MULTILINE)
_CHECKLIST_RE = re.compile(_shim.CHECKLIST_RE_PATTERN, re.MULTILINE)
_CODE_BLOCK_RE = re.compile(_shim.CODE_BLOCK_RE_PATTERN, re.MULTILINE)
_PATH_LINE_RE = re.compile(_shim.PATH_LINE_RE_PATTERN, re.MULTILINE)
# R2/KTD8 executable-acceptance regex: the acceptance field must name a runnable
# check (a `code span` or a ``` fenced block). DATA from the vendored shim.
_ACCEPTANCE_EXECUTABLE_RE = re.compile(_shim.ACCEPTANCE_EXECUTABLE_RE_PATTERN, re.MULTILINE)
# R4: explicit `_none_` declaration accepted for context-links presence. The
# none-marker is `_none_` / `none` / `None` (case-insensitive); hard-coded here to
# match the vendored CONTEXT_PARSING none-marker the home-lab validator uses.
_NONE_MARKER_RE = re.compile(r"^_?none_?$", re.IGNORECASE)
# Already LOWERCASED in the vendored shim to match the `.lower()` compare below.
_PLACEHOLDER_LINES = frozenset(_shim.PLACEHOLDER_LINES)


# Contract headers match whatever their letter case, as in the home-lab gate.
_CANONICAL_HEADERS = {header.lower(): header for header in _CONTRACT_FIELD_HEADERS.values()}
_FENCE_LINE_RE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def _split_sections(body: str) -> dict[str, str]:
    """Split a card body on `### H3` headers. Returns {header_text: section_text}.

    Mirrors home-lab `_extract_fields`: a heading inside a fenced code example is
    content. The body's Risk decides which sections a card needs, so an example that
    shows `### Risk` must not replace the card's own.
    """
    fence = ""
    offset = 0
    matches: list[re.Match[str]] = []
    for line in body.splitlines(keepends=True):
        fence_match = _FENCE_LINE_RE.match(line)
        if fence_match:
            marker, rest = fence_match.groups()
            if fence:
                # Only a bare, same-kind fence at least as long can close.
                if marker[0] == fence[0] and len(marker) >= len(fence) and not rest.strip():
                    fence = ""
            elif marker[0] != "`" or "`" not in rest:
                fence = marker
        elif not fence:
            match = _HEADER_RE.match(body, offset)
            if match is not None:
                matches.append(match)
        offset += len(line)

    sections: dict[str, str] = {}
    for i, m in enumerate(matches):
        header = m.group(1).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        sections[_CANONICAL_HEADERS.get(header.lower(), header)] = body[start:end].strip()
    return sections


# #1000 R3: the Risk tier vocabulary and the UNKNOWN marker. The generated
# SEMANTIC_CHECKS deliberately carry no risk entry — the tier-vocabulary check is
# mission-control's own READER logic (KTD2), so these live here, not in the
# vendored DATA. `UNKNOWN` is exact-uppercase; the tiers are exact-lowercase
# (matching the config/labels.json `risk:<level>` option values).
_RISK_TIER_VOCABULARY = ("low", "medium", "high", "very-high")
_RISK_UNKNOWN_TOKEN = "UNKNOWN"
# The justification seeded alongside UNKNOWN — the missing Architect assessment
# is the one sentence the section carries until the Architect fills it in.
_RISK_UNKNOWN_JUSTIFICATION = "Architect has not yet assessed blast radius."


def _risk_from_body(body: str) -> tuple[str | None, list[str]]:
    """Parse the `### Risk` section of a card body (the single Risk reader, #1000 R3).

    The body is the ONLY source of a card's Risk: the sidecar ``risk`` value, the
    frontmatter ``risk:`` line, and any ``risk:<level>`` label are projections or
    scaffold seeds, never consulted here. Returns ``(token, errors)``:

    * ``token`` is a vocabulary tier or ``UNKNOWN`` exactly when the section is
      well-formed — a first line equal to one of the tokens and at least one
      justification line below it that is neither empty nor a placeholder.
    * ``errors`` is non-empty exactly when the section is missing, empty, or
      malformed; every message names "Risk" so blocking gaps are greppable.

    Works on a bare body or a full prepared draft (front matter + H1 + body): the
    header parser only sees ``###`` sections, so both shapes parse identically.
    """
    section = _split_sections(body).get("Risk")
    if section is None:
        return None, [
            "Missing Risk section: expected '### Risk' opening with a tier token "
            "(low, medium, high, very-high, or UNKNOWN) followed by a one-sentence justification."
        ]
    non_empty = [ln.strip() for ln in section.splitlines() if ln.strip()]
    if not non_empty:
        return None, [
            "Risk section is empty: expected a tier token (low, medium, high, "
            "very-high, or UNKNOWN) on the first line and a one-sentence justification."
        ]
    token = non_empty[0]
    if token not in (*_RISK_TIER_VOCABULARY, _RISK_UNKNOWN_TOKEN):
        return None, [
            "Risk section must open with a tier token (low, medium, high, "
            f"very-high, or UNKNOWN); {token!r} is not one."
        ]
    justification = [ln for ln in non_empty[1:] if ln.lower() not in _PLACEHOLDER_LINES]
    if not justification:
        return None, [
            "Risk section is missing its justification: add a one-sentence "
            "rationale below the tier token."
        ]
    return token, []


def _required_contract_field_keys(issue_type: str, risk: str) -> list[str]:
    required_by_field = {
        field: bool(_CONTRACT_REQUIRED_MATRIX.get("default_required", False))
        for field in _CONTRACT_REQUIRED_MATRIX["axes"]["field"]
    }
    for rule in _CONTRACT_REQUIRED_MATRIX["rules"]:
        if rule["issue_type"] not in ("*", issue_type) or rule["risk"] not in ("*", risk):
            continue
        for field in rule["fields"]:
            required_by_field[field] = bool(rule["required"])
    return [
        field
        for field in _CONTRACT_REQUIRED_MATRIX["axes"]["field"]
        if required_by_field.get(field) and field not in _CONTRACT_AUTO_FIELDS
    ]


def _contract_issue_type(issue_type: str | None, labels: set[str]) -> str:
    """The type that keys the matrix, from the caller's type and the type labels.

    When they disagree, the first in the matrix's axis order wins, as in the home-lab
    gate. `defect` is last, so adding it to a capability never relaxes anything. With no
    known type the answer is "*", which matches only the rules every type shares.
    """
    for known in _CONTRACT_REQUIRED_MATRIX["axes"]["issue_type"]:
        if known == issue_type or known in labels:
            return str(known)
    return issue_type or "*"


def _body_risk_tier(sections: dict[str, str]) -> str:
    """The tier on the first line of `### Risk`, or "*" when there is no real tier.

    This only keys the matrix. `_risk_from_body` judges the section's format.
    """
    lines = sections.get("Risk", "").splitlines()
    tier = lines[0].strip().lower() if lines else ""
    return tier if tier in _RISK_TIER_VOCABULARY else "*"


def _risk_conflicts(tier: str, risk: str | None, labels: set[str]) -> list[str]:
    """Risk metadata and `risk:<level>` labels must repeat the body's tier, never change it."""
    if tier == "*":
        return []
    errors = []
    if risk and risk != tier:
        errors.append(
            f"**Risk**: body tier '{tier}' does not match the risk metadata '{risk}'; "
            "reconcile the body and metadata before planning"
        )
    for label in sorted(labels):
        prefix, _, level = label.partition(":")
        level = level.strip().lower()
        if prefix == "risk" and level in _RISK_TIER_VOCABULARY and level != tier:
            errors.append(
                f"**Risk**: body tier '{tier}' does not match label '{label}'; "
                "reconcile the body and label before planning"
            )
    return errors


def validate_card_body(
    body: str,
    *,
    issue_type: str | None = None,
    risk: str | None = None,
    labels: Iterable[str] = (),
    title: str = "",
) -> tuple[bool, list[str]]:
    """Run the card_validator schema check on an issue body.

    Mirrors home-lab card_validator.py's high-leverage checks. When that
    file's contract changes, update this shim in the same PR.

    With the body alone, every card needs the full baseline and nothing more. Once the
    caller supplies an issue type, ``risk`` or labels, the generated matrix decides,
    keyed by the type and by the tier in the body's own Risk section, and that section
    must be well formed. An unknown type gets the rules every type shares, never the
    five-section form. ``risk`` and any ``risk:<level>`` label are only checked against
    the body; they never choose the requirements.

    Returns (is_valid, errors), in this order:
      1. Risk metadata or labels that contradict the body.
      2. All required H3 sections present.
      3. Acceptance criteria has at least one `- [ ]` / `* [ ]` checklist item, and is
         EXECUTABLE (R2/KTD8): a criterion names a runnable check, as a `code span` or
         a ``` fenced block.
      4. Verification has at least one fenced code block (≥2 ``` markers).
      5. Files expected to change has at least one path-like line.
      6. No required section consists of only placeholder lines — EXCEPT the
         Context library links `_none_` declaration (R4), which is a valid
         "no link applies" marker, not leftover placeholder chrome.
      7. A low-risk defect that omits a relaxed baseline section stays outside the
         Tier-0 security boundary, scanned over ``title`` and the whole body.
      8. The QA Directive is valid when filled in, and present under `qa:required`.
      9. Risk opens with a tier and gives a justification (not with the body alone).
    Checks 7 and 8 use the home-lab validator's exact wording.
    """
    sections = _split_sections(body)
    label_set = {label for label in labels if label}
    has_metadata = bool(issue_type or risk or label_set)
    tier = _body_risk_tier(sections)
    errors = _risk_conflicts(tier, risk, label_set)

    required_headers: Sequence[str] = _REQUIRED_H3_HEADERS
    relaxed_fields: list[str] = []
    if has_metadata:
        required_fields = _required_contract_field_keys(
            _contract_issue_type(issue_type, label_set), tier
        )
        required_headers = [_CONTRACT_FIELD_HEADERS[field] for field in required_fields]
        relaxed_fields = [
            field
            for field in _required_contract_field_keys("*", tier)
            if field not in required_fields
        ]

    missing = [h for h in required_headers if h not in sections]
    if missing:
        errors.append(f"Missing required H3 sections: {missing}")

    if "Acceptance criteria" in sections:
        ac = sections["Acceptance criteria"]
        if not _CHECKLIST_RE.search(ac):
            errors.append(
                "'Acceptance criteria' has no `- [ ]` checklist item "
                "(card_validator requires at least one)"
            )
        elif not _ACCEPTANCE_EXECUTABLE_RE.search(ac):
            errors.append(
                "'Acceptance criteria' is not executable (card_validator "
                "requires each criterion to name a runnable check -- a `code "
                "span` or a ``` fenced block -- with its expected result)"
            )

    if "Verification" in sections:
        v = sections["Verification"]
        # Need at least 2 ``` markers to form one fenced block
        if len(_CODE_BLOCK_RE.findall(v)) < 2:
            errors.append(
                "'Verification' has no fenced code block "
                "(card_validator requires at least one ``` block)"
            )

    if "Files expected to change" in sections:
        f = sections["Files expected to change"]
        if not _PATH_LINE_RE.search(f):
            errors.append(
                "'Files expected to change' has no path-like line "
                "(card_validator requires at least one `dir/file` style entry)"
            )

    for header in required_headers:
        if header not in sections:
            continue
        text = sections[header].strip()
        # R4: a whole-field `_none_` on Context library links is a valid
        # declaration, not a placeholder-only section.
        if header == "Context library links" and _NONE_MARKER_RE.match(text):
            continue
        if not text:
            errors.append(f"'{header}' is empty")
            continue
        # Strip blank lines + check whether all remaining lines are placeholders
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if lines and all(ln.lower() in _PLACEHOLDER_LINES for ln in lines):
            errors.append(f"'{header}' contains only placeholder text")

    fields = {
        field: sections[header]
        for field, header in _CONTRACT_FIELD_HEADERS.items()
        if header in sections
    }
    boundary_failure = qa_directive.tier0_boundary_failure(
        qa_directive.missing_relaxed_fields(fields, relaxed_fields), title, body
    )
    if boundary_failure:
        errors.append(boundary_failure)
    _directive, qa_failures = qa_directive.check_qa_directive(fields.get("qa_directive"), label_set)
    errors.extend(qa_failures)

    # #1000 R3: the Risk section's FORMAT (tier token + justification) is
    # mission-control reader logic layered on the matrix, which only keys off the tier.
    # A malformed Risk (prose first line, missing justification, unrecognized token)
    # blocks here.
    if has_metadata:
        _risk_token, risk_errors = _risk_from_body(body)
        errors.extend(risk_errors)

    return (len(errors) == 0, errors)


def validate_card_body_for_context(
    body: str,
    issue_type: str,
    risk: str | None,
    *,
    labels: Iterable[str] = (),
    title: str = "",
) -> tuple[bool, list[str]]:
    """Validate an issue body whose issue type is known, or "*" when it is not.

    ``risk`` is metadata to check against the body, which alone decides the
    requirements. Pass ``labels`` and ``title`` whenever the caller has them:
    `qa:required`, a contradicting risk label and a title inside the security boundary
    are invisible without them.
    """
    return validate_card_body(body, issue_type=issue_type, risk=risk, labels=labels, title=title)


def _validate_fetched_issue(data: dict[str, Any]) -> tuple[bool, list[str]]:
    """Validate a GitHub issue payload with its own body, title and labels.

    An issue without a type label gets the rules every type shares, so a high-risk card
    cannot skip its extra sections by not being labeled.
    """
    body = data.get("body") or ""
    if not body.strip():
        return False, ["Issue has empty body"]
    title, labels = data.get("title") or "", _issue_label_names(data)
    return validate_card_body_for_context(body, "*", None, labels=labels, title=title)


def _issue_label_names(data: dict[str, Any]) -> list[str]:
    """Label names from an issue payload, which lists them as objects or as strings."""
    names = (
        label.get("name") if isinstance(label, dict) else label
        for label in data.get("labels") or []
    )
    return [str(name) for name in names if name]


class CardValidationError(RuntimeError):
    """Raised when an issue body fails the card_validator schema check.
    `main()` catches RuntimeError and exits non-zero — using a typed
    subclass lets future callers inspect the failure programmatically
    while preserving the standard CLI exit-code path."""

    def __init__(self, issue_ref: str, errors: list[str]):
        self.issue_ref = issue_ref
        self.errors = errors
        super().__init__(
            f"INVALID: {issue_ref} fails card_validator schema check: " + "; ".join(errors)
        )


def flow_validate_card(repo: str, number: int, fmt: str) -> None:
    """Fetch an issue body via gh, run card_validator, report result.

    Consistent with other flow helpers: raises RuntimeError on failure
    (caught by main() → exit 1). Does NOT call sys.exit() directly —
    that would bypass main()'s formatted-error path and break programmatic
    callers who import this function."""
    issue_ref = f"{repo}#{number}"
    try:
        data = _rest_get(f"repos/{ORG}/{repo}/issues/{number}")
    except RuntimeError as e:
        raise RuntimeError(f"Could not fetch issue {issue_ref}: {e}") from e
    is_valid, errors = _validate_fetched_issue(data)
    if is_valid:
        _out(f"VALID: {issue_ref} passes card_validator schema check.", fmt)
        return

    # For JSON callers, emit the structured payload before raising.
    # The CardValidationError still propagates so main() exits 1.
    if fmt == "json":
        _out({"valid": False, "errors": errors, "issue": issue_ref}, fmt)
    else:
        print(f"INVALID: {issue_ref} fails card_validator schema check:")
        for err in errors:
            print(f"   - {err}")
    raise CardValidationError(issue_ref, errors)


def flow_compile_qa_intake(
    repo: str,
    number: int,
    build: str,
    requester: str = "mission-control",
    intake_format: str = "markdown",
) -> None:
    """Compile a card's `mode: hermod` QA Directive into a team-hermod request.

    Prints the request and writes nothing to GitHub. Refuses, with no output on stdout,
    when the card itself fails validation, when its directive is missing or invalid, or
    when the directive does not route to team-hermod.
    """
    issue_ref = f"{ORG}/{repo}#{number}"
    try:
        data = _rest_get(f"repos/{ORG}/{repo}/issues/{number}")
    except RuntimeError as e:
        raise RuntimeError(f"Could not fetch issue {issue_ref}: {e}") from e
    is_valid, errors = _validate_fetched_issue(data)
    if not is_valid:
        raise CardValidationError(issue_ref, errors)

    labels = _issue_label_names(data)
    section = _split_sections(data["body"]).get("QA Directive")
    directive, _failures = qa_directive.check_qa_directive(section, labels)
    if directive is None or directive["mode"] != "hermod":
        raise RuntimeError(
            f"{issue_ref} has no QA Directive with mode hermod, so there is no intake to compile"
        )
    if directive["type"] and directive["type"] not in qa_directive.JOB_TYPES:
        _warn(
            "the QA Directive's type is not one of "
            f"{', '.join(qa_directive.JOB_TYPES)}; compiling an e2e request"
        )
    try:
        payload = qa_directive.compile_qa_intake_payload(
            directive,
            title=data.get("title") or "",
            source_issue=issue_ref,
            build=build,
            requester=requester,
            labels=labels,
        )
    except qa_directive.QaIntakeError as e:
        raise RuntimeError(f"Cannot compile a QA intake for {issue_ref}: {e}") from e
    if intake_format == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(qa_directive.render_qa_intake_markdown(payload), end="")


# ===========================
# CONFIG OPERATIONS
# ===========================


def config_show(fmt: str) -> None:
    """Display loaded configuration."""
    config = load_config()
    sdlc_path = config.get("sdlc_path", "unknown")

    if fmt == "json":
        _out(config, fmt)
        return

    print("\nInfiquetra SDLC Manager Configuration")
    print(f"SDLC Path: {sdlc_path}")
    print(f"Organization: {ORG}")

    pm = config.get("project_mappings", {})
    projects = pm.get("projects", {})
    print(f"\nProjects: {len(projects)}")
    for name, proj in projects.items():
        print(
            f"  - {name}: #{proj['number']} — {proj.get('name', '')} ({len(proj.get('repositories', []))} repos)"
        )

    labels = config.get("labels", {}).get("labels", [])
    print(f"\nLabels: {len(labels)} defined")

    beads = config.get("legacy_rollout_config", {})
    summary = beads.get("summary", {})
    print(
        f"\nRollout: {summary.get('completed', 0)}/{summary.get('total_repos', 0)} repos complete"
    )

    # Per-user defaults (Phase C)
    defaults = load_user_defaults()
    print(f"\nUser defaults: {_USER_DEFAULTS_PATH}")
    if defaults:
        for key in _USER_DEFAULTS_KEYS:
            if key in defaults:
                print(f"  {key:22s} = {defaults[key]!r}")
    else:
        print("  (none — run `config init-defaults` to seed)")


def config_show_defaults(fmt: str) -> None:
    """Display the current per-user defaults from ~/.claude/sdlc-defaults.json."""
    defaults = load_user_defaults()
    if fmt == "json":
        _out({"path": str(_USER_DEFAULTS_PATH), "defaults": defaults}, fmt)
        return
    print(f"\nUser defaults: {_USER_DEFAULTS_PATH}")
    if not defaults:
        print("  (none set — run `config init-defaults` to seed)")
        return
    for key in _USER_DEFAULTS_KEYS:
        if key in defaults:
            print(f"  {key:22s} = {defaults[key]!r}")
        else:
            print(f"  {key:22s} = (not set)")


def config_init_defaults(non_interactive: bool, fmt: str) -> None:
    """First-run wizard: seed ~/.claude/sdlc-defaults.json.

    Interactive by default — prompts for each key with the existing value
    (or a sensible suggestion) as the default. Type a value to override;
    press Enter to accept the suggestion; type '-' to skip / unset.

    --non-interactive seeds with auto-detected values only (gh login as
    assignee; default_project=<sole-project> ONLY if exactly one project
    mapped in config — no guessing on multi-project orgs). Useful for
    CI / scripted setup.

    **Both modes preserve existing values** — running this command again
    against an already-populated defaults file does NOT clobber it. Keys
    not recognized by the current schema (e.g., from a future plugin
    version) are also preserved. Re-running is safe."""
    existing = load_user_defaults()
    new: dict[str, Any] = dict(existing)  # start from existing; preserve unknown keys

    # Always re-fetch the gh login (in case the operator changed accounts)
    gh_login = _fetch_gh_login()

    # Auto-detect default_project if exactly one project is mapped
    auto_project: str | None = None
    try:
        cfg = load_config()
        projects = cfg.get("project_mappings", {}).get("projects", {})
        if len(projects) == 1:
            auto_project = next(iter(projects.keys()))
    except Exception:
        pass  # config load failed; not fatal for the wizard

    # Field-by-field seeding. For each key, the order is:
    #   suggested = existing[key] OR auto-detected OR a built-in default
    suggestions = {
        "assignee": gh_login or existing.get("assignee"),
        "default_project": existing.get("default_project") or auto_project,
        "default_status": existing.get("default_status") or "Backlog",
        "default_priority": existing.get("default_priority") or "medium-priority",
        "default_initiative": existing.get("default_initiative"),  # no default
        "default_objective": existing.get("default_objective"),  # no default
        "preferred_repos": existing.get("preferred_repos") or [],
    }

    if non_interactive:
        # Seed with suggestions only
        for key in _USER_DEFAULTS_KEYS:
            if suggestions.get(key) not in (None, []):
                new[key] = suggestions[key]
        save_user_defaults(new)
        if fmt == "json":
            _out({"saved_to": str(_USER_DEFAULTS_PATH), "defaults": new}, fmt)
        else:
            print(f"Seeded {_USER_DEFAULTS_PATH} with auto-detected values:")
            for key in _USER_DEFAULTS_KEYS:
                if key in new:
                    print(f"  {key:22s} = {new[key]!r}")
        return

    # Interactive wizard
    print(f"\nFirst-run wizard for {_USER_DEFAULTS_PATH}")
    print("Press Enter to accept the [default]; type a value to override; type '-' to skip.\n")

    for key in _USER_DEFAULTS_KEYS:
        suggestion = suggestions.get(key)
        if key == "preferred_repos":
            current = ", ".join(suggestion) if suggestion else ""
            prompt = f"  preferred_repos (comma-separated) [{current}]: "
            try:
                answer = input(prompt).strip()
            except (EOFError, KeyboardInterrupt):
                print("\nWizard aborted (no changes saved).")
                return
            if answer == "-":
                new.pop(key, None)
            elif answer:
                new[key] = [r.strip() for r in answer.split(",") if r.strip()]
            elif suggestion:
                new[key] = suggestion
            continue

        display = repr(suggestion) if suggestion is not None else "(not set)"
        prompt = f"  {key} [{display}]: "
        try:
            answer = input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print("\nWizard aborted (no changes saved).")
            return
        if answer == "-":
            new.pop(key, None)
        elif answer:
            new[key] = answer
        elif suggestion is not None:
            new[key] = suggestion
        # else: leave unset

    save_user_defaults(new)
    print(f"\nSaved to {_USER_DEFAULTS_PATH}")
    config_show_defaults(fmt)


# ===========================
# CLI
# ===========================

_ISSUE_TYPES = (
    "capability",
    "enhancement",
    "defect",
    "exploration",
    "context-update",
)
# Active prepared-issue teams (KTD17): Asgard (shaping/rapid-action profile) and
# CAMPPS (strict actionable dispatch profile on the initiative execution board).
# Mount Olympus is retired historical context and is not an active prepare target.
_TEAM_CHOICES = ("asgard", "campps")
_DISPATCH_ACTIONABLE_TYPES = frozenset({"capability", "enhancement", "defect"})
_ISSUE_TYPE_LABELS = {
    "capability": ["capability", "needs-plan"],
    "enhancement": ["enhancement", "needs-plan"],
    "defect": ["defect", "needs-plan"],
    "exploration": ["exploration", "research"],
    "context-update": ["context-update", "documentation"],
}
_PREPARED_DRAFT_DIR = Path("docs") / "sdlc-issue-drafts"
_SOURCE_SEARCH_DIRS = (
    Path(".claude") / "saga",
    Path("docs") / "plans",
    Path("docs") / "brainstorms",
    Path("docs") / "ideation",
    Path("docs") / "reviews",
    Path("docs") / "work-sessions",
    Path("docs") / "sdlc-issue-drafts",
)
_SOURCE_HINT_DIRS = {
    "plan": (Path("docs") / "plans",),
    "brainstorm": (Path("docs") / "brainstorms",),
    "requirements": (Path("docs") / "brainstorms",),
    "idea": (Path("docs") / "ideation",),
    "ideation": (Path("docs") / "ideation",),
    "review": (Path("docs") / "reviews",),
    "work": (Path("docs") / "work-sessions",),
    "resume": (Path("docs") / "work-sessions", Path(".claude") / "saga"),
    "draft": (Path("docs") / "sdlc-issue-drafts",),
}

_CONTRACT_ISSUE_TYPES = frozenset(
    {
        "capability",
        "enhancement",
        "defect",
    }
)
# Issue types where the capability-adaptive fields are relevant (size,
# etc.). The orchestrator's planner reads these to inform sequencing /
# capacity decisions; non-capability cards don't need them.
#
# IMPORTANT — PROJECT FIELD REALITY (verified 2026-05-04):
# As of today, the only single-select field on the Olympus project (#1) is
# `Status`. `Initiative`, `Objective`, `Capability Size`, `Business Value`,
# `Target Quarter` are all "decided, not yet created" per
# Phase A carry-over #2 in `infiquetra-sdlc`. The interactive flow is built
# to handle the post-create world (per-project schema discovery silently
# skips prompts for fields the project doesn't expose), so today operators
# will see ONLY the Status prompt. The skip is intentional, not a bug.
# When the operator runs the field-creation runbook in
# `infiquetra-sdlc/docs/operations/operational-reference.md`, the
# additional prompts light up automatically.
_CAPABILITY_ADAPTIVE_TYPES = frozenset({"capability"})

# ---------------------------------------------------------------------------
# Prepared-issue compile + approve machinery (U11)
# ---------------------------------------------------------------------------
# Two ORTHOGONAL durable axes, kept separate on purpose:
#   - `state`          : the creation-pipeline state (blocked -> ready_to_create
#                        -> mapping_pending -> created). UNCHANGED by U11 so the
#                        existing readiness/create-prepared contract + tests hold.
#   - `approval_state` : the human gate U11 adds. A cleanly-compiled draft lands
#                        in NEEDS_OPERATOR_APPROVAL (recorded durably in BOTH the
#                        sidecar and the draft front-matter) and is NOT
#                        auto-created. Batch approval transitions it to APPROVED.
# A blocked draft has approval_state=None — it never reaches the gate.
_PREPARE_STATE_BLOCKED = "blocked"
_PREPARE_STATE_READY = "ready_to_create"
_APPROVAL_NEEDS_OPERATOR = "needs_operator_approval"
_APPROVAL_APPROVED = "approved"
# approval_state values from which a draft may be batch-approved. Only a draft
# sitting in the gate is approvable; an already-approved draft is SKIPPED (its
# approved_at timestamp is preserved, not rewritten) so approval is a true no-op.
_APPROVABLE_APPROVAL_STATES = frozenset({_APPROVAL_NEEDS_OPERATOR})

# Project FIELDS a prepared card carries, computed offline at prepare time from
# the issue's own metadata and RECORDED in the sidecar for a future create-time
# consumer (consumption is a follow-up unit, not wired here). These are card
# VALUES (not the project's live field schema): "field-schema discovery" against
# a real project stays behind `_resolve_project_field` (live GraphQL), which
# `flow set-field` uses. Lifecycle Origin is the auto-populated field (R10) —
# never author-supplied. Risk is deliberately NOT among these fields: decision
# E1 (#1000, 2026-09-13) retired the risk project-field projection — Risk lives
# in the body's `### Risk` section and is re-derived from it on every read;
# no board field ever carries the value. Historical sidecars keep whatever key
# they were written with; nothing reads it, so no migration.
_PREPARED_FIELD_OBJECTIVE = "Objective"
_PREPARED_FIELD_ISSUE_TYPE = "Issue Type"
_PREPARED_FIELD_LIFECYCLE_ORIGIN = "Lifecycle Origin"
_PREPARED_FIELD_STAGE = "Stage"


@dataclass
class PreparedReadiness:
    profile: str
    passed: bool
    blocking_gaps: list[str]
    warnings: list[str]


@dataclass
class SourceArtifact:
    ref: str
    kind: str
    title: str
    content: str
    inferred_maturity: str
    path: str | None = None
    url: str | None = None
    branch: str | None = None
    # Saga-owned readiness detail (#942): the owner's routing command (live
    # states only) and its diagnostic prose, carried as plain strings so the
    # sidecar payload (asdict) stays serializable and create-prepared never
    # re-derives them.
    readiness_next_action: str | None = None
    readiness_diagnostic: str | None = None


@dataclass
class PreparedIssue:
    title: str
    repo: str
    issue_type: str
    team: str
    project: str
    status: str
    labels: list[str]
    risk: str | None
    mode: str | None
    body: str
    handoff_maturity: str | None = None
    # W10 (R77): Stage is author-supplied on every prepared draft — no default
    # and no handoff-maturity mapping (operator ruling on sdlc#91 OQ1). `None`
    # stays `None` at authoring time; readiness refuses it before creation.
    stage: str | None = None
    source_artifact: dict[str, Any] | None = None
    project_fields: dict[str, str] | None = None
    draft_path: str | None = None
    sidecar_path: str | None = None


def _prepared_project_fields(
    issue: PreparedIssue,
    source_artifact: SourceArtifact | None,
    objective: str | None = None,
) -> dict[str, str]:
    """Resolve the project-field values a prepared card will carry (U11).

    Pure/offline: derives values from the issue's own metadata + the handoff
    source, so tests run without a live GitHub call. These values are RECORDED
    in the sidecar (`project_fields`) for a LATER create-time consumer to set on
    the live card — that consumption is a FOLLOW-UP unit and is NOT wired here.
    `create` does not yet read `project_fields`, and `_resolve_project_field`
    currently RAISES on a field the live project doesn't expose (per-field
    tolerance for not-yet-created fields is also a follow-up, not implemented
    here). We only record non-empty values so the sidecar reflects what we could
    populate; do not read more into the presence of this key than "recorded".

    The Objective is recorded only when the operator names one (#111): the
    handoff source's ref is a path, URL, or branch — never an Objective option —
    so deriving the field from the source wrote a false operator choice into
    both the sidecar and the verdict log.
    """
    fields: dict[str, str] = {_PREPARED_FIELD_ISSUE_TYPE: issue.issue_type}
    # Risk is NOT recorded here — decision E1 (#1000) retired the project-field
    # projection; the body's `### Risk` section is the only source, re-derived
    # on read.
    # Lifecycle Origin is auto-populated from the handoff maturity that drove
    # this draft (R10) — it is the compile step's record of "where this card
    # came from", never an author-required input.
    if issue.handoff_maturity:
        fields[_PREPARED_FIELD_LIFECYCLE_ORIGIN] = issue.handoff_maturity
    # Stage is recorded only when the author supplied one (W10) — it never gets
    # a derived value, so an absent author Stage stays absent here too.
    if issue.stage:
        fields[_PREPARED_FIELD_STAGE] = issue.stage
    # Objective is carried only when the operator names one (#111); the
    # handoff source never supplies it. An absent Objective stays absent here,
    # and the suggestion step then records no objective override.
    if objective:
        fields[_PREPARED_FIELD_OBJECTIVE] = objective
    return fields


def _validate_prepare_objective(project_name: str, objective: str) -> str:
    """Reject an --objective that names no live Objective option on the project.

    Live discovery, like every other field read in this file: the board is the
    only authority on its option names. Called from the `issue prepare` dispatch
    arm — `issue_prepare` itself stays pure/offline and records the value
    verbatim.
    """
    field = _resolve_project_field(project_name, _PREPARED_FIELD_OBJECTIVE)
    options = [str(entry.get("name", "")) for entry in field.get("options", [])]
    if objective not in options:
        known = ", ".join(options) if options else "(the field exposes no options)"
        raise RuntimeError(
            f"Unknown Objective {objective!r} for project {project_name!r}; "
            f"expected one of {known}. List them with "
            f"`flow field-options --project {project_name} --field Objective`."
        )
    return objective


@dataclass
class MutationStep:
    action: str
    detail: str


@dataclass
class MutationPlan:
    draft_path: str
    repo: str
    issue_type: str
    team: str
    project: str
    status: str
    steps: list[MutationStep]
    mapping_missing: bool = False


def _issue_expected_labels(issue_type: str) -> list[str]:
    return list(_ISSUE_TYPE_LABELS.get(issue_type, [issue_type]))


def _normalize_label_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        return [item.strip() for item in raw.split(",") if item.strip()]
    return []


def _source_artifact_payload(artifact: SourceArtifact | None) -> dict[str, Any] | None:
    if not artifact:
        return None
    payload = asdict(artifact)
    content = str(payload.pop("content", "")).strip()
    if content:
        payload["content_excerpt"] = content[:1200]
    return payload


def _markdown_title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip() or fallback
    return fallback


# ---------------------------------------------------------------------------
# Readiness owner (#942): vocabulary and assessment live in this package's
# handoff_envelope module. This consumer loads that sibling, gates it, and
# delegates — it never infers maturity locally.
# ---------------------------------------------------------------------------

#: Contract major this consumer requires of the readiness owner.
_SAGA_READINESS_CONTRACT_MAJOR = 1

#: The full declared vocabulary the owner must recognize. This is a validation
#: probe (every value must self-classify), NOT a routing table — routing
#: decisions come from the owner's assessments alone.
_SAGA_READINESS_VOCABULARY = (
    "idea-ready",
    "requirements-ready",
    "plan-ready",
    "resume-ready",
    "deferred-context",
    "pending-confirmation",
)

_READINESS_OWNER_NAME = "handoff_envelope.py"


def _load_saga_readiness_owner() -> Any:
    """Load this package's handoff_envelope module (the readiness owner).

    A missing sibling is one dependency error. The caller never falls back to
    local inference (#942).
    """
    owner_path = Path(__file__).resolve().parent / _READINESS_OWNER_NAME
    if not owner_path.is_file():
        raise RuntimeError(
            "Saga readiness owner dependency problem: "
            f"{_READINESS_OWNER_NAME} is not beside sdlc_manager.py."
        )
    spec = importlib.util.spec_from_file_location(
        "mission_control_handoff_envelope", owner_path
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Saga readiness owner module is unloadable: {owner_path}")
    try:
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except (OSError, ImportError, SyntaxError) as e:
        raise RuntimeError(
            "Saga readiness owner dependency problem: "
            f"{_READINESS_OWNER_NAME} could not be loaded ({e})."
        ) from e
    return module


def _saga_readiness_owner() -> Any:
    """Return the Saga readiness owner after a contract and vocabulary gate.

    Gates in order: contract major, required API surface, then a functional
    vocabulary probe (each known value must self-classify). Any mismatch is an
    incompatibility error — never a silent fallback (#942).
    """
    owner = _load_saga_readiness_owner()
    major = getattr(owner, "READINESS_CONTRACT_MAJOR", None)
    if major != _SAGA_READINESS_CONTRACT_MAJOR:
        raise RuntimeError(
            "Saga readiness owner is incompatible: contract major "
            f"{major!r} != required {_SAGA_READINESS_CONTRACT_MAJOR}. Fix: upgrade "
            "the saga plugin to the readiness-owner release."
        )
    assess_source = getattr(owner, "assess_source", None)
    assess_declared = getattr(owner, "assess_declared", None)
    if not callable(assess_source) or not callable(assess_declared):
        raise RuntimeError(
            "Saga readiness owner is incompatible: missing required API "
            "(assess_source/assess_declared). Fix: upgrade the saga plugin."
        )
    for value in _SAGA_READINESS_VOCABULARY:
        try:
            probe = assess_declared(value, "contract-probe", declaration_required=False)
        except Exception as e:
            raise RuntimeError(
                "Saga readiness owner is incompatible: vocabulary probe failed for "
                f"{value!r} ({e}). Fix: upgrade the saga plugin."
            ) from e
        if getattr(probe, "maturity", None) != value:
            raise RuntimeError(
                "Saga readiness owner is incompatible: vocabulary probe misclassifies "
                f"{value!r} as {getattr(probe, 'maturity', None)!r}. Fix: upgrade the "
                "saga plugin."
            )
    return owner


def _infer_kind_from_path(path: Path) -> str:
    normalized = path.as_posix()
    if "docs/ideation/" in normalized:
        return "ideation"
    if "docs/brainstorms/" in normalized:
        return "brainstorm"
    if "docs/plans/" in normalized:
        return "plan"
    if "docs/reviews/" in normalized:
        return "review"
    if "docs/work-sessions/" in normalized:
        return "work-session"
    if "docs/sdlc-issue-drafts/" in normalized:
        return "prepared-draft"
    if ".claude/saga/" in normalized:
        return "loop-state"
    return "local-file"


def _source_from_local_path(path: Path, root: Path | None = None) -> SourceArtifact:
    root = root or Path.cwd()
    resolved = path.expanduser()
    if not resolved.is_absolute():
        resolved = root / resolved
    if not resolved.exists() or not resolved.is_file():
        raise RuntimeError(f"Source artifact path does not exist or is not a file: {path}")
    try:
        display_path = resolved.relative_to(root).as_posix()
    except ValueError:
        display_path = resolved.as_posix()
    # #942: readiness is Saga-owned. The owner assesses the published source —
    # declaration reads, out-of-root refusal, vocabulary classification — and
    # this consumer acts on the assessment instead of a folder fallback.
    # Review finding #2: the assessment happens BEFORE any byte of the file is
    # read, so a refused source is never opened; and the bytes then come from
    # the assessment's own read (`assessment.path_read`), which is the
    # re-anchored twin when the owner re-anchored — read, draft, sidecar, and
    # published source agree on the chosen source instead of pairing the
    # twin's identity with the outside original's content.
    readiness_owner = _saga_readiness_owner()
    assessment = readiness_owner.assess_source(display_path, root)
    if assessment.refused:
        raise RuntimeError(
            f"Source artifact refused (out-of-root): {display_path}. Sources must "
            "live inside the declared root; name the source inside the root."
        )
    maturity = assessment.maturity
    if not maturity or maturity.startswith("unknown:"):
        raise RuntimeError(
            f"Source artifact readiness problem for {display_path}: "
            f"{maturity or 'blank'}. {assessment.diagnostic}".strip()
        )
    if not assessment.path_read:
        raise RuntimeError(
            f"Source artifact readiness problem for {display_path}: the Saga "
            f"owner resolved no readable file ({maturity})."
        )
    content = Path(assessment.path_read).read_text(encoding="utf-8")
    return SourceArtifact(
        ref=assessment.published_source,
        kind=_infer_kind_from_path(Path(display_path)),
        title=_markdown_title(content, Path(assessment.path_read).stem),
        content=content,
        inferred_maturity=maturity,
        path=display_path,
        readiness_next_action=assessment.next_action or None,
        readiness_diagnostic=assessment.diagnostic or None,
    )


def _source_from_github_url(url: str) -> SourceArtifact:
    match = re.match(
        r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/"
        r"(?P<kind>issues|pull)/(?P<number>\d+)(?:\b|/|$)",
        url.strip(),
    )
    if not match:
        raise RuntimeError(f"Unsupported GitHub source URL: {url}")

    owner = match.group("owner")
    repo = match.group("repo")
    number = match.group("number")
    is_pr = match.group("kind") == "pull"
    resource = "pr" if is_pr else "issue"
    try:
        raw = _gh(
            [
                resource,
                "view",
                number,
                "--repo",
                f"{owner}/{repo}",
                "--json",
                "title,body,url",
            ]
        )
        data = json.loads(raw)
    except Exception as e:
        raise RuntimeError(f"Could not fetch GitHub source artifact {url}: {e}") from e

    title = str(data.get("title") or f"{repo}#{number}").strip()
    body = str(data.get("body") or "").strip()
    content = f"# {title}\n\n{body}".strip()
    published = str(data.get("url") or url)
    # #942: even a URL seed is classified by the Saga owner, not assumed here.
    readiness_owner = _saga_readiness_owner()
    assessment = readiness_owner.assess_declared(
        "resume-ready" if is_pr else "requirements-ready", published, declaration_required=False
    )
    return SourceArtifact(
        ref=f"{owner}/{repo}#{number}",
        kind="github-pr" if is_pr else "github-issue",
        title=title,
        content=content,
        inferred_maturity=assessment.maturity,
        url=published,
        readiness_next_action=assessment.next_action or None,
        readiness_diagnostic=assessment.diagnostic or None,
    )


def _source_from_branch_ref(ref: str, root: Path | None = None) -> SourceArtifact:
    root = root or Path.cwd()
    branch = ref.removeprefix("branch:").strip() or "HEAD"
    if branch in {"current", "current-branch", "current branch"}:
        branch = _run_git_command(["git", "branch", "--show-current"], root) or "HEAD"
    head = _run_git_command(["git", "rev-parse", branch], root)
    try:
        upstream = _run_git_command(
            ["git", "rev-parse", "--abbrev-ref", f"{branch}@{{upstream}}"], root
        )
    except RuntimeError:
        upstream = "none"
    status = _run_git_command(["git", "status", "--short", "--branch"], root)
    content = (
        f"# Branch handoff: {branch}\n\n"
        f"- Branch: {branch}\n"
        f"- HEAD: {head}\n"
        f"- Upstream: {upstream}\n\n"
        "## Working tree\n\n"
        f"```text\n{status}\n```\n"
    )
    # #942: the branch seed is classified by the Saga owner, not assumed here.
    readiness_owner = _saga_readiness_owner()
    assessment = readiness_owner.assess_declared(
        "resume-ready", f"branch:{branch}", declaration_required=False
    )
    return SourceArtifact(
        ref=f"branch:{branch}",
        kind="branch",
        title=f"Branch handoff: {branch}",
        content=content,
        inferred_maturity=assessment.maturity,
        branch=branch,
        readiness_next_action=assessment.next_action or None,
        readiness_diagnostic=assessment.diagnostic or None,
    )


def _hint_search_dirs(hint: str) -> tuple[Path, ...]:
    lower = hint.lower()
    dirs: list[Path] = []
    for word, paths in _SOURCE_HINT_DIRS.items():
        if word in lower:
            dirs.extend(paths)
    if dirs:
        return tuple(dict.fromkeys(dirs))
    return _SOURCE_SEARCH_DIRS


def _source_matches_hint(path: Path, text: str, hint: str) -> bool:
    lower = hint.lower()
    ignored_terms = set(_SOURCE_HINT_DIRS) | {
        "from",
        "the",
        "this",
        "that",
        "issue",
        "handoff",
        "hand",
        "off",
        "create",
        "using",
        "use",
        "based",
        "for",
    }
    terms = [
        term for term in re.findall(r"[a-z0-9][a-z0-9-]{2,}", lower) if term not in ignored_terms
    ]
    if not terms:
        return True
    haystack = f"{path.stem}\n{text[:2000]}".lower()
    return all(term in haystack for term in terms[:4])


def find_source_artifacts(hint: str, root: Path | None = None) -> list[SourceArtifact]:
    root = root or Path.cwd()
    matches: list[tuple[float, SourceArtifact]] = []
    for rel_dir in _hint_search_dirs(hint):
        search_dir = root / rel_dir
        if not search_dir.exists():
            continue
        for candidate in search_dir.rglob("*.md"):
            if not candidate.is_file():
                continue
            text = candidate.read_text(encoding="utf-8")
            if _source_matches_hint(candidate, text, hint):
                try:
                    artifact = _source_from_local_path(candidate, root)
                except RuntimeError:
                    # Review finding #6: a non-routable candidate is simply
                    # not a match — an undeclared, blank, or refused file is
                    # skipped and the search continues instead of aborting.
                    continue
                matches.append((candidate.stat().st_mtime, artifact))
    matches.sort(key=lambda item: item[0], reverse=True)
    return [artifact for _, artifact in matches]


def resolve_source_artifact(ref_or_hint: str, root: Path | None = None) -> SourceArtifact:
    root = root or Path.cwd()
    ref = ref_or_hint.strip()
    if not ref:
        raise RuntimeError("Source artifact reference is empty")

    path = Path(ref).expanduser()
    if path.exists() or (not path.is_absolute() and (root / path).exists()):
        return _source_from_local_path(path, root)
    if ref.startswith("https://github.com/"):
        return _source_from_github_url(ref)
    if ref.startswith("branch:") or ref in {"current-branch", "current branch"}:
        return _source_from_branch_ref(ref, root)

    matches = find_source_artifacts(ref, root)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        searched = ", ".join(str(path) for path in _hint_search_dirs(ref))
        raise RuntimeError(f"No source artifact matched {ref!r}. Searched: {searched}")
    choices = ", ".join(artifact.ref for artifact in matches[:10])
    raise RuntimeError(f"Ambiguous source artifact hint {ref!r}. Matches: {choices}")


def _natural_language_source_hint(text: str) -> str | None:
    lower = text.lower()
    if not any(word in lower for word in _SOURCE_HINT_DIRS):
        return None
    if re.search(r"\b(from|handoff|hand off|using|use|based on)\b", lower):
        return text
    return None


def _resolve_prepare_source(
    source_parts: list[str],
    source_file: str | None,
    from_ref: str | None,
    root: Path | None = None,
) -> tuple[str, SourceArtifact | None]:
    root = root or Path.cwd()
    if from_ref:
        artifact = resolve_source_artifact(from_ref, root)
        return artifact.content, artifact
    if source_file:
        artifact = _source_from_local_path(Path(source_file), root)
        return artifact.content, artifact
    if source_parts:
        source = " ".join(source_parts)
        natural_hint = _natural_language_source_hint(source)
        if natural_hint:
            artifact = resolve_source_artifact(natural_hint, root)
            return artifact.content, artifact
        return source, None
    if not sys.stdin.isatty():
        return sys.stdin.read(), None
    raise RuntimeError("Provide source text as an argument, stdin, --source-file, or --from")


def _parse_draft_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    metadata: dict[str, str] = {}
    for line in text[4:end].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        metadata[key.strip()] = value.strip()
    return metadata, text[end + 5 :].lstrip()


def _strip_draft_h1(body: str) -> tuple[str | None, str]:
    lines = body.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("# "):
            title = line[2:].strip()
            remaining = "\n".join(lines[index + 1 :]).lstrip()
            return title, remaining
        if line.strip():
            break
    return None, body


def _strip_frontmatter_and_title(text: str) -> tuple[dict[str, str], str]:
    """Strip all leading YAML front-matter blocks and H1 titles from text."""
    current = text.strip()
    merged_metadata: dict[str, str] = {}
    while current.startswith("---\n"):
        metadata, remaining = _parse_draft_frontmatter(current)
        if not metadata and remaining == current:
            break
        merged_metadata.update(metadata)
        current = remaining.strip()
    while True:
        title, remaining = _strip_draft_h1(current)
        if title is None:
            break
        if "title" not in merged_metadata:
            merged_metadata["title"] = title
        current = remaining.strip()
    if "\n\n## Created Issue\n" in current:
        current = current.split("\n\n## Created Issue\n", 1)[0].rstrip()
    elif current.startswith("## Created Issue\n"):
        current = ""
    return merged_metadata, current.strip()


def _render_draft_markdown(issue: PreparedIssue, approval_state: str | None = None) -> str:
    labels = ", ".join(issue.labels)
    frontmatter = [
        "---",
        f"title: {issue.title}",
        f"repo: {issue.repo}",
        f"type: {issue.issue_type}",
        f"team: {issue.team}",
        f"project: {issue.project}",
        *([f"status: {issue.status}"] if issue.status else []),
        f"labels: {labels}",
    ]
    if issue.stage:
        # W10: emitted ONLY when a value is present, matching the risk / mode /
        # handoff_maturity form. `_parse_draft_frontmatter` is a naive
        # split(":", 1) — f"stage: {None}" would be stored as the authored
        # string "None" and pass readiness as a real Stage (sdlc#91 D2).
        frontmatter.append(f"stage: {issue.stage}")
    if issue.risk:
        frontmatter.append(f"risk: {issue.risk}")
    if issue.mode:
        frontmatter.append(f"mode: {issue.mode}")
    if issue.handoff_maturity:
        frontmatter.append(f"handoff_maturity: {issue.handoff_maturity}")
    # Durably record the approval state in the draft front-matter too (U11), so
    # the human gate survives independent of the sidecar (front-matter is what
    # an operator reads when reviewing the draft markdown directly).
    if approval_state:
        frontmatter.append(f"approval_state: {approval_state}")
    frontmatter.append("---")
    _, clean_body = _strip_frontmatter_and_title(issue.body)
    return "\n".join(frontmatter) + f"\n\n# {issue.title}\n\n{clean_body.rstrip()}\n"


def _render_handoff_context(
    handoff_maturity: str | None,
    source_artifact: SourceArtifact | None,
    next_action: str | None = None,
) -> str:
    if not handoff_maturity and not source_artifact:
        return ""
    maturity = handoff_maturity or "requirements-ready"
    lines = [
        "### Handoff maturity",
        maturity,
    ]
    # #942: the suggested next action is Saga-owned — rendered only when the
    # owner supplied one (live states carry a command; pending-confirmation and
    # deferred-context carry clarification prose or nothing at all, never a
    # locally invented route).
    if next_action:
        lines.extend(["", "### Suggested next action", next_action])
    if source_artifact:
        lines.extend(
            [
                "",
                "### Source context",
                f"- Source: {source_artifact.ref}",
                f"- Source type: {source_artifact.kind}",
                f"- Source title: {source_artifact.title}",
            ]
        )
        if source_artifact.url:
            lines.append(f"- Source URL: {source_artifact.url}")
        if source_artifact.branch:
            lines.append(f"- Source branch: {source_artifact.branch}")
    return "\n\n" + "\n".join(lines) + "\n"


def _context_links_from_source(source_artifact: SourceArtifact | None) -> str:
    if not source_artifact:
        return "_none_"
    if source_artifact.url:
        return f"- source_context: {source_artifact.url}"
    if source_artifact.path:
        return f"- source_context: {source_artifact.path}"
    return "_none_"


def _contract_field_placeholder(
    field: str,
    source: str,
    source_artifact: SourceArtifact | None,
    risk: str | None = None,
) -> str:
    if field == "objective":
        return source
    if field == "context_library_links":
        return _context_links_from_source(source_artifact)
    if field == "acceptance_criteria":
        return "- [ ] _No response_"
    if field == "risk":
        # #1000 R3: the compiled scaffold seeds the body Risk with the supplied
        # tier, or UNKNOWN when none was supplied. The seed is never a bare
        # token — it always carries a justification line so the seeded section
        # passes the Risk reader; UNKNOWN passes prepare/create with the
        # missing-Architect warning instead of blocking.
        if risk in _RISK_TIER_VOCABULARY:
            return (
                f"{risk}\n"
                "Risk seeded from the prepare request; confirm the blast radius before Active."
            )
        return f"{_RISK_UNKNOWN_TOKEN}\n{_RISK_UNKNOWN_JUSTIFICATION}"
    return "_No response_"


def _contract_scaffold_body(
    source: str,
    issue_type: str,
    risk: str | None,
    source_artifact: SourceArtifact | None,
) -> str:
    sections: list[str] = []
    for field in _required_contract_field_keys(issue_type, risk):
        header = _CONTRACT_FIELD_HEADERS[field]
        value = _contract_field_placeholder(field, source, source_artifact, risk)
        sections.append(f"### {header}\n{value}")
    return "\n\n".join(sections)


# Retired by issue #94: prepare no longer stamps an issue-type tier band, but
# every draft prepared before #94 still ends with this section. It stays in the
# strip list so a --from revision of such a draft drops it; otherwise the strip
# loop stops at it and the older handoff sections above it are duplicated.
_RETIRED_TIER_BAND_SECTION = "### Recommended Tier Band"

# Machine-rendered handoff sections (review-finding #5 cascade): a prepare
# owns these the way it owns the sidecar mirror — they are re-rendered from
# the current maturity/artifact on every compile, never carried from a prior
# generation. The list also holds the retired tier band, which is stripped but
# never re-rendered (see _RETIRED_TIER_BAND_SECTION).
_HANDOFF_CONTEXT_SECTIONS = (
    "### Handoff maturity",
    "### Suggested next action",
    "### Source context",
    _RETIRED_TIER_BAND_SECTION,
)


def _strip_trailing_handoff_context(body: str) -> str:
    """Drop machine-rendered handoff sections from the tail of a supplied body.

    A revision chain passes the prior draft in as the --from source still
    carrying ITS handoff sections; passing those through verbatim would keep
    the PREVIOUS source's identity in the body while the sidecar records the
    new one. Stripping the trailing machine sections lets the caller re-render
    them from the current maturity/artifact, keeping read, draft, sidecar, and
    published handoff in agreement (R9). Only unfenced trailing headings are
    touched. The retired tier band section of a pre-#94 draft is stripped too
    and is not re-rendered.
    """
    lines = body.splitlines()
    while lines:
        in_fence = False
        last_heading = -1
        for idx, line in enumerate(lines):
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
                continue
            if not in_fence and line.startswith("### "):
                last_heading = idx
        if last_heading == -1:
            break
        if lines[last_heading].strip() not in _HANDOFF_CONTEXT_SECTIONS:
            break
        del lines[last_heading:]
    return "\n".join(lines).rstrip()


def _source_to_issue_body(
    source: str,
    issue_type: str,
    team: str,
    repo: str,
    risk: str | None,
    mode: str | None,
    handoff_maturity: str | None = None,
    source_artifact: SourceArtifact | None = None,
    next_action: str | None = None,
) -> str:
    _, clean_source = _strip_frontmatter_and_title(source)
    stripped = clean_source.strip()
    if "### " in stripped:
        # The handoff sections are machine-rendered projections of THIS
        # prepare (like the sidecar), not author content — a revision chain
        # passes the prior draft in as the source, so its stale sections are
        # stripped and re-rendered from the current maturity/artifact
        # (review-finding #5 cascade: R9 requires the body's source context
        # to agree with the sidecar on the chosen source).
        return _strip_trailing_handoff_context(stripped) + _render_handoff_context(
            handoff_maturity, source_artifact, next_action
        )
    if issue_type in _DISPATCH_ACTIONABLE_TYPES:
        return _contract_scaffold_body(
            stripped, issue_type, risk, source_artifact
        ) + _render_handoff_context(handoff_maturity, source_artifact, next_action)
    if team == "asgard":
        return f"""### Intent
{stripped}

### Target repo / surface
{repo}

### Mode
{mode or "TBD"}

### Constraints
TBD

### Risk
{_RISK_UNKNOWN_TOKEN}
{_RISK_UNKNOWN_JUSTIFICATION}

### Transfer notes
- [ ] Record any explicit cross-team transfer target, or leave as none.
""" + _render_handoff_context(handoff_maturity, source_artifact, next_action)
    return f"""### Objective
{stripped}

### Acceptance criteria
- [ ] TBD

### Out-of-scope / non-goals
TBD

### Files expected to change
TBD

### Tests to add or update
TBD

### Verification
TBD
""" + _render_handoff_context(handoff_maturity, source_artifact, next_action)


def _safe_slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:48].strip("-") or "issue"


def _unique_draft_path(draft_dir: Path, title: str) -> Path:
    date_prefix = datetime.now(UTC).strftime("%Y-%m-%d")
    base = f"{date_prefix}-{_safe_slug(title)}"
    candidate = draft_dir / f"{base}.md"
    index = 2
    while candidate.exists() or candidate.with_suffix(".json").exists():
        candidate = draft_dir / f"{base}-{index}.md"
        index += 1
    return candidate


def _read_prepared_issue(draft_path: Path) -> PreparedIssue:
    text = draft_path.read_text(encoding="utf-8")
    metadata, body_with_title = _parse_draft_frontmatter(text)
    h1_title, body = _strip_draft_h1(body_with_title)
    sidecar_path = draft_path.with_suffix(".json")
    if not sidecar_path.exists():
        raise RuntimeError(f"Missing prepared issue sidecar: {sidecar_path}")
    try:
        sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Malformed prepared issue sidecar {sidecar_path}: {e}") from e
    if not isinstance(sidecar, dict):
        raise RuntimeError(f"Prepared issue sidecar {sidecar_path} is not a JSON object")

    def field(name: str, sidecar_name: str | None = None) -> str:
        value = metadata.get(name) or sidecar.get(sidecar_name or name)
        return str(value).strip() if value is not None else ""

    issue = PreparedIssue(
        title=field("title") or h1_title or draft_path.stem,
        repo=field("repo"),
        issue_type=field("type", "issue_type"),
        team=field("team"),
        project=field("project"),
        status=field("status"),
        labels=_normalize_label_list(metadata.get("labels") or sidecar.get("labels")),
        # #1000 R3: Risk is re-derived from the body on every read — the
        # frontmatter/sidecar `risk` values are write-time projections. A
        # hand-edit of the body's Risk section is therefore honored (the R3b
        # fill-in path) without touching the metadata.
        risk=_risk_from_body(body)[0],
        mode=field("mode") or None,
        stage=field("stage") or None,
        body=body.strip(),
        handoff_maturity=field("handoff_maturity") or None,
        source_artifact=sidecar.get("source_artifact")
        if isinstance(sidecar.get("source_artifact"), dict)
        else None,
        project_fields=sidecar.get("project_fields")
        if isinstance(sidecar.get("project_fields"), dict)
        else None,
        draft_path=str(draft_path),
        sidecar_path=str(sidecar_path),
    )

    for key, value in {
        "repo": issue.repo,
        "type": issue.issue_type,
        "team": issue.team,
        "project": issue.project,
    }.items():
        sidecar_key = "issue_type" if key == "type" else key
        if metadata.get(key) and sidecar.get(sidecar_key) and metadata[key] != sidecar[sidecar_key]:
            raise RuntimeError(
                f"Draft metadata {key}={metadata[key]!r} conflicts with sidecar "
                f"{sidecar_key}={sidecar[sidecar_key]!r}"
            )
        if not value:
            raise RuntimeError(f"Prepared issue draft is missing required metadata: {key}")
    # KTD8 (review finding #9): the frontmatter-sidecar mirror must agree on
    # handoff_maturity too, so a one-sided hand-edit cannot be honored
    # silently. The key is optional on both carriers — checked only when BOTH
    # are present, so an absent declaration never blocks.
    frontmatter_maturity = metadata.get("handoff_maturity")
    sidecar_maturity = sidecar.get("handoff_maturity")
    if frontmatter_maturity and sidecar_maturity and frontmatter_maturity != sidecar_maturity:
        raise RuntimeError(
            f"Draft metadata handoff_maturity={frontmatter_maturity!r} conflicts "
            f"with sidecar handoff_maturity={sidecar_maturity!r}"
        )
    if issue.issue_type not in _ISSUE_TYPES:
        raise RuntimeError(f"Unknown issue type in prepared draft: {issue.issue_type}")
    if issue.team not in _TEAM_CHOICES:
        raise RuntimeError(f"Unknown team in prepared draft: {issue.team}")
    if issue.stage and not issue.status:
        # W10 cycle-5 (F-3, sdlc#91): the R3b fill-in path repairs a stage-less
        # blocked draft by adding ONLY `stage:` — stage-less prepare legitimately
        # emitted no `status:` line, because no default is derivable without a
        # Stage. Apply the entry-option default on read, BEFORE readiness
        # evaluates: the declared Stage makes the default resolvable, and the
        # create path then writes a real Status instead of an empty one.
        issue.status = _stage_entry_options().get(issue.stage, "")
    return issue


def _load_bundled(name: str):
    """Load ``<this file's directory>/_bundled/<name>.py`` under a unique module name.

    A bare ``import <name>`` answers with whatever ``sys.modules`` already holds
    under that name; in one process that ran another package's tests first it
    can be a different module of the same name (saga ships a CLI wrapper called
    ``intent_envelope``). Loading by path removes the dependency on import order.
    """
    import importlib.util

    module_path = Path(__file__).resolve().parent / "_bundled" / f"{name}.py"
    key = f"_mission_control_bundled_{name}@{module_path.parent}"
    cached = sys.modules.get(key)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(key, module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"bundled module {name!r} not found at {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(key, None)
        raise
    return module


def _load_intent_envelope() -> Any:
    """Load the canonical fleet intent-envelope module (#380) through the vendored shim.

    Lazy on purpose: only the issue-capture surfaces that touch an envelope pay the
    fleet-core resolution cost; every other verb imports nothing new.
    """
    # The build-time Fleet Core bundle replaces the upstream fleet_commons_shim, whose
    # resolution ladder is Claude-specific runtime discovery this package must not
    # retain. scripts/bundle_fleet_module.py writes the bundle, so the module is on
    # disk at install time and Fleet Core is never installed separately.
    return _load_bundled("intent_envelope")


def _intent_envelope_readiness_error(body: str) -> str | None:
    """Schema-validate an issue draft's intent-envelope block at capture time (#380).

    Absent block -> ``None`` (the envelope is optional at capture). A present-but-invalid
    block is a BLOCKING gap — the ship policy an `/outcome start` will trust must be
    schema-valid the moment it is authored, never discovered broken downstream.
    """
    intent_envelope = _load_intent_envelope()
    try:
        intent_envelope.envelope_from_issue_body(body)
    except intent_envelope.IntentEnvelopeError as exc:
        return f"Invalid intent envelope block: {exc}"
    return None


def issue_render_intent_envelope(
    run_mode: str,
    *,
    reviews_required: str | None = None,
    merge: str | None = None,
    deploy_nonprod: str | None = None,
    authored_by: str = "",
) -> str:
    """Render the schema-validated ship-policy envelope block for an issue body (#380).

    This is the CAPTURE-side producer: the autonomy answers are recorded once, on the
    issue, through the fleet's single interview registry (`apply_answers` — typed,
    closed-vocabulary, fail-closed), so `/outcome start` can read them and skip the
    run-start interview instead of re-interrogating the operator (S-22 / H-F2-9).
    """
    intent_envelope = _load_intent_envelope()
    answers: dict[str, str] = {"run_mode": run_mode}
    if reviews_required is not None:
        answers["reviews_required"] = reviews_required
    if merge is not None:
        answers["merge"] = merge
    if deploy_nonprod is not None:
        answers["deploy_nonprod"] = deploy_nonprod
    try:
        envelope = intent_envelope.apply_answers(
            answers,
            source="issue-capture",
            authored_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            authored_by=authored_by,
        )
    except intent_envelope.IntentEnvelopeError as exc:
        raise RuntimeError(f"intent-envelope: {exc}") from exc  # main()'s clean-error path
    block = str(intent_envelope.render_issue_block(envelope))
    print(block, end="")
    return block


def _unfenced_lines(text: str) -> list[str]:
    """Return lines that occur outside of fenced code blocks (``` or ~~~)."""
    in_fence = False
    result: list[str] = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if not in_fence:
            result.append(line)
    return result


def _extract_unfenced_headers(body: str) -> list[tuple[int, str]]:
    """Extract (level, header_text) for markdown headers outside code fences."""
    in_fence = False
    headers: list[tuple[int, str]] = []
    for line in body.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if not in_fence:
            m3 = re.match(r"^###\s+(.+?)\s*$", line)
            if m3:
                headers.append((3, m3.group(1).strip()))
                continue
            m2 = re.match(r"^##\s+(.+?)\s*$", line)
            if m2:
                headers.append((2, m2.group(1).strip()))
    return headers


def _saga_maturity_block(maturity: str) -> str | None:
    """Saga-owned readiness verdict for a stored handoff maturity (#942).

    Returns a blocking-gap message, or None when the owner accepts the value:
    a live state, or a declared non-routing state (deferred-context /
    pending-confirmation) that is creatable but never routed. A dependency
    failure is a blocking gap here — create-prepared reports it and refuses
    to route instead of crashing or silently trusting the value.
    """
    try:
        readiness_owner = _saga_readiness_owner()
        assessment = readiness_owner.assess_declared(maturity, "", declaration_required=False)
    except RuntimeError as e:
        return f"Handoff maturity {maturity!r} could not be verified: {e}"
    if not assessment.maturity or assessment.maturity.startswith("unknown:"):
        return (
            f"Unknown handoff maturity {maturity!r} — the Saga owner classifies it as "
            f"{assessment.maturity or 'blank'}"
        )
    if assessment.routable:
        return None
    if assessment.maturity in ("deferred-context", "pending-confirmation"):
        return None
    return (
        f"Unknown handoff maturity {maturity!r} — the Saga owner classifies it as "
        f"{assessment.maturity or 'blank'}"
    )


def _maturity_declaration_conflicts(
    explicit_maturity: str, source_artifact: SourceArtifact
) -> list[str]:
    """Ruling 942-5: reconcile an explicit --maturity with the source's declaration.

    Re-assesses the artifact's named source through the owner and blocks only on
    a POSITIVELY-confirmed declaration: a declaration-class source (draft
    sidecar, Saga state), or a pending-confirmation / deferred-context value,
    which only a real declaration can produce. A path-only fallback is not a
    declaration, so the override keeps winning there. Known contract residue
    (flagged to the review): a plain-class file whose FRONTMATTER declares a
    ready-state value is indistinguishable from the path-only fallback through
    the owner's major-1 contract, so the override also wins there.
    """
    readiness_owner = _saga_readiness_owner()
    named = source_artifact.path or source_artifact.ref
    try:
        assessment = readiness_owner.assess_source(named)
    except RuntimeError:
        # The owner cannot re-resolve the named source (dependency problem, or
        # a path outside the process root). Nothing is confirmed, so no gap —
        # readiness still governs the recorded maturity.
        return []
    if assessment.refused:
        return []
    declared = assessment.maturity
    confirmed = bool(assessment.declaration_required) or declared in (
        "pending-confirmation",
        "deferred-context",
    )
    if (
        not confirmed
        or declared == explicit_maturity
        or declared != source_artifact.inferred_maturity
    ):
        return []
    return [
        f"--maturity {explicit_maturity!r} conflicts with the source's declared "
        f"handoff maturity {declared!r} ({named}); an override must not promote an "
        "artifact whose own declaration says otherwise"
    ]


def _readiness_for_prepared_issue(
    issue: PreparedIssue, extra_blocking_gaps: list[str] | None = None
) -> PreparedReadiness:
    blocking: list[str] = list(extra_blocking_gaps or [])
    warnings: list[str] = []

    if issue.draft_path and Path(issue.draft_path).is_file():
        draft_text = Path(issue.draft_path).read_text(encoding="utf-8")
        unfenced_draft_lines = _unfenced_lines(draft_text)
        fence_count = sum(1 for line in unfenced_draft_lines if line.strip() == "---")
        if fence_count > 2:
            blocking.append(
                f"Prepared draft has multi-fence front matter ({fence_count} '---' fences found; expected 2)"
            )

    unfenced_body_lines = _unfenced_lines(issue.body)
    if any(line.strip() == "---" for line in unfenced_body_lines):
        blocking.append("Prepared issue body contains multi-fence front-matter fences ('---')")

    headers = _extract_unfenced_headers(issue.body)
    h3_headers = [h for level, h in headers if level == 3]
    h3_counts = Counter(h3_headers)
    duplicate_h3 = [h for h, count in h3_counts.items() if count > 1]
    if duplicate_h3:
        blocking.append(f"Duplicate H3 sections found in body: {duplicate_h3}")

    h2_headers = {h for level, h in headers if level == 2}
    duplicated_levels = sorted(h2_headers & set(h3_headers))
    if duplicated_levels:
        blocking.append(f"Duplicated section pairs between H2 and H3 headers: {duplicated_levels}")

    envelope_error = _intent_envelope_readiness_error(issue.body)
    if envelope_error:
        blocking.append(envelope_error)

    # W10 cycle-5 repair (operator ruling of 2026-08-30, sdlc#91): readiness
    # accepts any Status configured WITHIN the declared Stage plus the
    # cross-cutting statuses (Blocked); retired, unknown, and out-of-Stage values
    # are still refused. The entry option (first configured name) is a DEFAULT,
    # not a closed set — R49's entry_option_rule defines defaulting, and R42
    # keeps Status consistency descriptive.
    stage_flow = _stage_flow_rules()
    stage_statuses = stage_flow.get("stage_statuses", {})
    cross_cutting = set(stage_flow.get("cross_cutting_statuses", []))
    if issue.status == "Ready":
        blocking.append("Prepared issues must not start in Ready")
    elif issue.stage:
        stage_configured = stage_statuses.get(issue.stage)
        if stage_configured is None:
            blocking.append(
                f"Unknown Stage {issue.stage!r}; its accepted Statuses cannot be derived "
                "for a Stage outside the schema's stage_flow stage_statuses"
            )
        elif issue.status not in set(stage_configured) | cross_cutting:
            blocking.append(
                f"Prepared issues at Stage {issue.stage!r} must start in one of the "
                f"Stage's configured Statuses {stage_configured!r} or the cross-cutting "
                f"statuses {sorted(cross_cutting)!r}, not {issue.status!r}"
            )

    if issue.project not in _active_project_choices():
        blocking.append(f"Unknown project {issue.project!r}")

    expected_labels = set(_issue_expected_labels(issue.issue_type))
    missing_labels = sorted(expected_labels - set(issue.labels))
    if missing_labels:
        blocking.append(f"Missing expected labels: {missing_labels}")

    # #942: the maturity vocabulary and verdict belong to the Saga owner. Live
    # states route; deferred-context and pending-confirmation are creatable
    # (with their clarification text, no live command); unknown values and
    # dependency failures block.
    if issue.handoff_maturity:
        maturity_block = _saga_maturity_block(issue.handoff_maturity)
        if maturity_block:
            blocking.append(maturity_block)
        elif issue.handoff_maturity == "deferred-context":
            warnings.append(
                "Handoff maturity deferred-context: parked — clarify current intent "
                "before planning or working this issue"
            )
        elif issue.handoff_maturity == "pending-confirmation":
            warnings.append(
                "Handoff maturity pending-confirmation: scope is proposed, not "
                "confirmed — an operator must confirm before any route exists"
            )
    else:
        warnings.append("Missing handoff maturity metadata")

    # W10 (R77, AE32): Stage is author-supplied, with no default and no
    # handoff-maturity mapping (operator ruling on sdlc#91 OQ1, 2026-08-29) —
    # the deliberate divergence from the handoff_maturity warning above.
    # `field()` returns "" (never None) when the key is absent, so treat missing
    # AND empty as absent and record a BLOCKING gap, not a warning.
    if not issue.stage:
        blocking.append(
            "Missing Stage metadata; Stage is author-supplied on every prepared "
            "draft and must be set before the issue is created"
        )

    sections = _split_sections(issue.body)
    if issue.issue_type in _DISPATCH_ACTIONABLE_TYPES:
        valid_body, body_errors = validate_card_body_for_context(
            issue.body, issue.issue_type, issue.risk, labels=issue.labels, title=issue.title
        )
        if not valid_body:
            blocking.extend(body_errors)
        if not issue.project:
            blocking.append("Missing target project")
        if not issue.risk:
            blocking.append("Missing author-visible risk metadata")
    elif issue.team == "campps":
        if issue.issue_type not in _DISPATCH_ACTIONABLE_TYPES:
            blocking.append(
                f"Issue type {issue.issue_type!r} is not a CAMPPS dispatch-ready task type"
            )
    elif issue.team == "asgard":
        required = {
            "Intent": "intent",
            "Target repo / surface": "target repo/surface",
            "Mode": "mode",
            "Constraints": "constraints",
            "Transfer notes": "transfer notes",
        }
        for header, label in required.items():
            text = sections.get(header, "").strip()
            if not text or text.upper() == "TBD":
                blocking.append(f"Missing Asgard {label}")
        if not issue.mode:
            blocking.append("Missing Asgard mode metadata")
        # #1000 R3/R4: the separate Asgard risk-metadata gate is retired — the
        # single Risk reader governs the body's `### Risk` for Asgard cards too
        # (missing, malformed, or UNKNOWN all flow through the same contract as
        # the actionable types above).
        _asgard_risk_token, asgard_risk_errors = _risk_from_body(issue.body)
        blocking.extend(asgard_risk_errors)

    # #1000 R4: UNKNOWN passes readiness — the card can be created — but the
    # missing Architect assessment is surfaced as a warning on every surface,
    # and the Planning-to-Active gate (planning_to_active_risk_ready) refuses
    # the move until a real tier lands in the body.
    if issue.risk == _RISK_UNKNOWN_TOKEN:
        warnings.append(
            "Risk is UNKNOWN: the Architect blast-radius assessment is missing; "
            "the card may be created but stays in Planning until the "
            "Planning-to-Active Risk gate receives a real tier."
        )

    return PreparedReadiness(
        profile=issue.team,
        passed=not blocking,
        blocking_gaps=blocking,
        warnings=warnings,
    )


def planning_to_active_risk_ready(body: str) -> bool:
    """Planning-to-Active Risk gate (#1000 R4): refuse any card whose body Risk
    is not a real, well-formed tier.

    Accepts a bare card body or a full prepared draft (front matter + H1 +
    sections) — the reader only looks at `### Risk` sections. A MISSING,
    UNKNOWN, or malformed Risk all refuse the move; only ``low`` / ``medium`` /
    ``high`` / ``very-high`` with a justification pass. This is the gate that
    keeps a created UNKNOWN-risk card in Planning until the Architect's
    assessment lands in the body.
    """
    token, _errors = _risk_from_body(body)
    return token in _RISK_TIER_VOCABULARY


# --------------------------------------------------------------------------- #
# Advisory triage suggestions (#1035)
#
# Every function below is opt-in behind `--suggest` and APPLIES NOTHING.  The
# author's `--type` / `--risk` / `--status` flags stay the decision; a model
# answer that differs from one of them is recorded as an override in the verdict
# log and nowhere else (DECISIONS {#1035-flag-is-the-decision-difference-is-the-
# override}).  A client failure leaves the draft exactly as it would have been.
# --------------------------------------------------------------------------- #

# The decision-id namespace the evaluation harness joins on.  Namespaced to this
# consumer so `jev eval` can score the prepare path separately from every other
# judgment point.
_SUGGEST_DECISION_PREFIX = "mission-control/issue-prepare"
_ISSUE_TYPES_REFERENCE = (
    Path(__file__).resolve().parent.parent / "skills" / "issues" / "references" / "issue-types.md"
)


def _fleet_commons(module: str) -> Any:
    """Load a bundled Fleet Core module, lazily.

    Lazy on purpose: a prepare without `--suggest` never imports the bundle, so
    the ordinary offline path keeps exactly the dependency graph it had before
    this card (plan KTD4, KTD6). The build-time bundle replaces
    fleet_commons_shim; the caller's module name is unchanged.

    Loaded by path under a unique name (#111 CI): the old sys.path insert plus
    short-name import let this package's bundle directory win later imports of
    the same short name in a shared process, so saga's tier consults silently
    ran against this package's `staffing` copy — whose bundle has no
    `jev_verbs` — and failed open.
    """
    return _load_bundled(module)


def _issue_types_policy_text() -> str:
    """This repository's own issue-type criteria, passed to the model as policy.

    Passing it lifted the research's probe from 17 to 19 of 30.  An unreadable
    reference is not an error: the question is still asked, just with the
    generic criteria the question set carries on its own.
    """
    try:
        return _ISSUE_TYPES_REFERENCE.read_text(encoding="utf-8")
    except OSError:
        return ""


def _suggestion_status_options(stage: str | None) -> list[str]:
    """Board Status candidates, read offline from the vendored schema.

    A stage narrows the list to its own options; with no stage the candidates
    are the ordered, de-duplicated union of every stage's list.  `issue prepare`
    has no `--stage` flag, so the union is what a command-line prepare gets --
    the narrowing branch serves the Python callers that do pass one.
    """
    rules = _stage_flow_rules().get("stage_statuses", {})
    if stage and stage in rules:
        return list(rules[stage])
    ordered: list[str] = []
    for options in rules.values():
        for option in options:
            if option not in ordered:
                ordered.append(option)
    return ordered


def _record_suggestion_verdicts(
    log: Any,
    client: Any,
    *,
    answers: dict[str, Any],
    suggestions: dict[str, Any],
    state: Any,
    questions: dict[str, Any],
    resolved_model: str,
    floor: float,
    log_dir: Path | None,
) -> None:
    """Append one verdict per answer, plus an override where the author differed.

    The author's own value rides along as the record's `label`: it is the best
    ground truth available at prepare time, and without it the evaluation
    harness cannot score accumulated history at all (plan R10a).

    An unwritable log never fails a prepare.  The draft is the product; the
    verdict is evidence about a suggestion that changed nothing.
    """
    for key, answer in answers.items():
        entry = suggestions.get(key) or {}
        try:
            record = log.record_verdict(
                decision_id=f"{_SUGGEST_DECISION_PREFIX}:{key}",
                state=state,
                questions=questions,
                answer=answer,
                confidence=client.answer_confidence(answer),
                threshold=floor,
                resolved_model=resolved_model,
                label=entry.get("chosen"),
                directory=log_dir,
            )
            if entry.get("overridden"):
                log.record_override(
                    verdict_hash=record["verdict_hash"],
                    chosen=entry.get("chosen"),
                    rationale=(
                        f"the author's prepare flag for {key} named "
                        f"{entry.get('chosen')!r}; the suggestion was "
                        f"{entry.get('suggested')!r}"
                    ),
                    directory=log_dir,
                )
        except Exception:  # noqa: BLE001 - evidence is never worth failing a draft for
            return


def _collect_suggestions(
    issue: PreparedIssue,
    *,
    objective_options: Sequence[str] = (),
    ask: Callable[..., Any] | None = None,
    client: Any = None,
    log: Any = None,
    log_dir: Path | None = None,
) -> dict[str, Any]:
    """Ask every triage question about one draft in one request, and shape the answers.

    Returns the `suggestions` block for the sidecar.  On any failure -- a client
    error, a timeout, a malformed body, or an unexpected exception from the
    vendor library -- it returns a block carrying the status and a note and
    nothing else, so the draft is written exactly as it would have been without
    `--suggest` (plan KTD5, R16).
    """
    try:
        client = client if client is not None else _fleet_commons("typesafe_client")
        ask = ask if ask is not None else client.ask
        log = log if log is not None else _fleet_commons("jev_log")
    except Exception as exc:  # noqa: BLE001 - a missing fleet-core is not a broken draft
        return {"status": "error", "note": f"the TypeSafe client could not be loaded ({exc})"}

    floor = triage_suggest.DEFAULT_CONFIDENCE_FLOOR
    # Read once: the reference is 309 lines and both the question's policy and
    # the state carry it.
    policy_text = _issue_types_policy_text()
    questions = triage_suggest.build_questions(
        issue_types=_ISSUE_TYPES,
        risk_levels=_RISK_TIER_VOCABULARY,
        status_options=_suggestion_status_options(issue.stage),
        objective_options=objective_options,
        policy_text=policy_text,
    )
    state = triage_suggest.build_state(issue.body, policy_text)

    try:
        result = ask(state, questions)
    except Exception as exc:  # noqa: BLE001 - never let a vendor exception escape a prepare
        return {"status": "error", "note": f"the request failed ({type(exc).__name__}: {exc})"}

    status = getattr(result, "status", "error")
    if status != "ok":
        return {
            "status": status,
            "note": getattr(result, "note", "") or "the request did not succeed",
        }

    answers = dict(getattr(result, "answers", {}) or {})
    suggestions = triage_suggest.shape_suggestions(
        answers,
        client=client,
        chosen_type=issue.issue_type,
        chosen_risk=issue.risk,
        chosen_status=issue.status,
        chosen_objective=(issue.project_fields or {}).get(_PREPARED_FIELD_OBJECTIVE),
        risk_levels=_RISK_TIER_VOCABULARY,
        floor=floor,
    )

    _record_suggestion_verdicts(
        log,
        client,
        answers=answers,
        suggestions=suggestions,
        state=state,
        questions=questions,
        resolved_model=getattr(result, "model", ""),
        floor=floor,
        log_dir=log_dir,
    )

    return {
        "status": "ok",
        "resolved_model": getattr(result, "model", ""),
        # Which truncation stages fired on the way out.  A shortened policy
        # document is the quiet way this judgment degrades, so it is recorded
        # rather than left invisible.
        "truncation": list(getattr(result, "truncation", ()) or ()),
        "floor": floor,
        # Nested rather than spread across this block: the board-status question
        # is keyed `status`, which would otherwise overwrite the client outcome
        # above and make a successful call read as a suggestion object.
        "judgments": suggestions,
    }


def _sidecar_payload(
    issue: PreparedIssue,
    readiness: PreparedReadiness,
    state: str,
    approval_state: str | None,
    suggestions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "schema_version": "1.0",
        "state": state,
        # The U11 human gate (None when blocked — a blocked draft never reaches
        # approval). Distinct from `state` (the creation pipeline) on purpose.
        "approval_state": approval_state,
        "title": issue.title,
        "repo": issue.repo,
        "issue_type": issue.issue_type,
        "team": issue.team,
        "project": issue.project,
        "status": issue.status,
        "stage": issue.stage,
        "labels": issue.labels,
        "risk": issue.risk,
        "mode": issue.mode,
        "handoff_maturity": issue.handoff_maturity,
        "source_artifact": issue.source_artifact,
        "project_fields": issue.project_fields or {},
        "draft_path": issue.draft_path,
        "sidecar_path": issue.sidecar_path,
        "readiness": asdict(readiness),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    if suggestions is not None:
        payload["suggestions"] = suggestions
        # The card's acceptance criterion names these two at the TOP level, so
        # they are mirrored there as well as carried inside the block.  A
        # failed call has neither: there is no suggestion to mirror.
        judgments = suggestions.get("judgments") or {}
        for key, sidecar_key in (
            (triage_suggest.QUESTION_TYPE, "type_suggestion"),
            (triage_suggest.QUESTION_RISK, "risk_suggestion"),
        ):
            if key in judgments:
                payload[sidecar_key] = judgments[key]
    return payload


def issue_prepare(
    repo: str,
    issue_type: str,
    team: str,
    project: str,
    source: str,
    title: str | None,
    status: str | None,
    risk: str | None,
    mode: str | None,
    handoff_maturity: str | None = None,
    source_artifact: SourceArtifact | None = None,
    draft_dir: Path | None = None,
    fmt: str = "text",
    stage: str | None = None,
    # #111: the operator's Objective decision, recorded verbatim.  No default
    # is derived: the handoff source's ref is a path, URL, or branch, never an
    # Objective option.  The command line validates membership against the live
    # field before calling; this function stays pure/offline.
    objective: str | None = None,
    # #1035: advisory triage suggestions.  Opt-in, apply nothing, and every one
    # of these defaults keeps the command exactly as offline as it was.
    suggest: bool = False,
    objective_options: Sequence[str] = (),
    ask: Callable[..., Any] | None = None,
    suggest_client: Any = None,
    suggest_log: Any = None,
    suggest_log_dir: Path | None = None,
) -> Path:
    if not source.strip():
        raise RuntimeError("issue prepare requires non-empty source text")
    if team not in _TEAM_CHOICES:
        raise RuntimeError(f"Unknown team {team!r}; expected one of {', '.join(_TEAM_CHOICES)}")
    if issue_type not in _ISSUE_TYPES:
        raise RuntimeError(f"Unknown issue type {issue_type!r}")
    active_projects = _active_project_choices()
    if project not in active_projects:
        raise RuntimeError(
            f"Unknown project {project!r}; expected one of {', '.join(active_projects)}"
        )

    # W10 repair (R49): the default Status is the entry option of the DECLARED
    # Stage — it exists only when the author supplied a Stage (Stage itself has
    # no default per the OQ1 ruling), so a stage-less prepare leaves Status
    # empty and readiness blocks on the missing Stage instead.
    safe_status = status or _stage_entry_options().get(stage or "", "")
    draft_title = title or f"{issue_type}: {repo} {team} work"
    # #942: maturity resolution order — explicit --maturity wins over the
    # artifact's Saga assessment; the artifact's owner-derived value comes
    # next; a text-only prepare (no --from, no --maturity) records NO handoff
    # maturity (review finding #5): readiness reports the missing-maturity
    # warning, nothing routes, and the owner is never loaded (lazy dependency:
    # no source, no assessment, no Saga requirement).
    next_action: str | None = None
    if handoff_maturity:
        readiness_owner = _saga_readiness_owner()
        published = ""
        if source_artifact is not None:
            published = source_artifact.url or source_artifact.path or source_artifact.ref
        assessment = readiness_owner.assess_declared(
            handoff_maturity, published, declaration_required=False
        )
        maturity = assessment.maturity
        if not maturity or maturity.startswith("unknown:"):
            diagnostic = f" {assessment.diagnostic}" if assessment.diagnostic else ""
            raise RuntimeError(
                f"Unknown handoff maturity {handoff_maturity!r} — the Saga owner "
                f"classifies it as {maturity or 'blank'}.{diagnostic}"
            )
        # A live route names its target; with no source artifact there is
        # nothing to route to, so the section is omitted rather than rendering
        # a command against an empty path.
        next_action = assessment.next_action or None if published else None
    elif source_artifact is not None:
        maturity = source_artifact.inferred_maturity
        if not maturity or maturity.startswith("unknown:"):
            diagnostic = (
                f" {source_artifact.readiness_diagnostic}"
                if source_artifact.readiness_diagnostic
                else ""
            )
            raise RuntimeError(
                f"Source artifact is not routable: readiness {maturity or 'blank'} "
                f"for {source_artifact.ref}.{diagnostic}"
            )
        next_action = source_artifact.readiness_next_action
    else:
        maturity = None
    # Ruling 942-5 (review finding #4): an explicit --maturity must reconcile
    # with the source's own declaration before it wins. A positively-confirmed
    # differing declaration (sidecar or state file, or a pending-confirmation /
    # deferred-context value that only a declaration can produce) blocks naming
    # both values; the override keeps winning over a path-only fallback, which
    # is not a declaration.
    extra_gaps: list[str] = []
    if handoff_maturity and source_artifact is not None:
        extra_gaps.extend(_maturity_declaration_conflicts(handoff_maturity, source_artifact))
    body = _source_to_issue_body(
        source, issue_type, team, repo, risk, mode, maturity, source_artifact, next_action
    )
    # Ruling 1000-2 (review finding #3): a `--risk` seed that contradicts a
    # well-formed `### Risk` section in a supplied body is recorded as a
    # blocking gap naming both values. The body stays authoritative; the
    # disagreement is loud instead of silently dropped on the floor. A
    # malformed or missing body section already blocks through the Risk reader.
    body_risk_token, body_risk_errors = _risk_from_body(body)
    if risk and body_risk_token and not body_risk_errors and body_risk_token != risk:
        extra_gaps.append(
            f"--risk {risk!r} conflicts with the body's `### Risk` token "
            f"{body_risk_token!r}; the body is authoritative — align the flag "
            "with the body or drop the flag before creation"
        )
    issue = PreparedIssue(
        title=draft_title,
        repo=repo,
        issue_type=issue_type,
        team=team,
        project=project,
        status=safe_status,
        labels=_issue_expected_labels(issue_type),
        # #1000 R3: the body is the source of Risk — the `--risk` argument only
        # seeded the compiled scaffold above and is never carried as metadata
        # past this point. Supplied bodies pass through untouched, so a missing
        # or malformed Risk section there derives None and blocks in readiness
        # no matter what --risk or the risk labels said.
        risk=body_risk_token,
        mode=mode,
        stage=stage,
        body=body,
        handoff_maturity=maturity,
        source_artifact=_source_artifact_payload(source_artifact),
    )
    # Record the project-field values the card will carry so the later live
    # `create` step can set them (U11). Offline — derived from issue metadata.
    issue.project_fields = _prepared_project_fields(issue, source_artifact, objective)
    # KTD9: the body produced by prepare must PASS the Phase C validator before
    # it can reach approval. The validator runs inside readiness (the olympus
    # profile calls validate_card_body), so a malformed body fails readiness and
    # is forced to `blocked` below — it never reaches `needs_operator_approval`.
    readiness = _readiness_for_prepared_issue(issue, extra_blocking_gaps=extra_gaps)

    target_dir = draft_dir or _PREPARED_DRAFT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    draft_path = _unique_draft_path(target_dir, draft_title)
    sidecar_path = draft_path.with_suffix(".json")
    issue.draft_path = str(draft_path)
    issue.sidecar_path = str(sidecar_path)

    # Creation-pipeline state is unchanged by U11 (ready_to_create / blocked).
    # The U11 human gate is the SEPARATE approval_state: a cleanly-compiled draft
    # lands in `needs_operator_approval` (NOT auto-created); a blocked draft has
    # no approval gate to enter.
    state = _PREPARE_STATE_READY if readiness.passed else _PREPARE_STATE_BLOCKED
    approval_state = _APPROVAL_NEEDS_OPERATOR if readiness.passed else None

    # #1035: the suggestions are collected AFTER the draft's every field and its
    # readiness verdict are settled, so no answer can reach a field, a gap, or a
    # label. The call is the last thing before serialization and the first thing
    # dropped on failure.
    suggestions = (
        _collect_suggestions(
            issue,
            objective_options=objective_options,
            ask=ask,
            client=suggest_client,
            log=suggest_log,
            log_dir=suggest_log_dir,
        )
        if suggest
        else None
    )

    draft_path.write_text(
        _render_draft_markdown(issue, approval_state=approval_state), encoding="utf-8"
    )
    sidecar_path.write_text(
        json.dumps(
            _sidecar_payload(issue, readiness, state, approval_state, suggestions),
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    if fmt == "json":
        output: dict[str, Any] = {
            "draft": str(draft_path),
            "sidecar": str(sidecar_path),
            "readiness": asdict(readiness),
        }
        if suggestions is not None:
            output["suggestions"] = suggestions
        _out(output, fmt)
    else:
        print(f"Prepared draft: {draft_path}")
        print(f"Readiness: {'passed' if readiness.passed else 'blocked'}")
        for gap in readiness.blocking_gaps:
            print(f"  - BLOCKING: {gap}")
        for warning in readiness.warnings:
            print(f"  - WARNING: {warning}")
        if suggestions is not None:
            if suggestions.get("status") == "ok":
                print("Suggestions (advisory — nothing was applied):")
                for line in triage_suggest.render_suggestions(suggestions.get("judgments") or {}):
                    print(line)
            else:
                print(
                    f"Suggestions: unavailable ({suggestions.get('status')}) — "
                    f"{suggestions.get('note', '')}"
                )
    return draft_path


#: File suffixes a source ref can end in that no Objective option uses (checked
#: against every board's vendored options; the live check is `--dry-run`).
_BOGUS_OBJECTIVE_SUFFIXES = (".md", ".markdown", ".txt", ".rst")


def _is_bogus_objective_label(value: Any) -> bool:
    """Whether a recorded objective label is really a handoff source ref.

    Pre-#111 prepares stored `source_artifact.ref` — a path, URL, or branch —
    as the operator's Objective. A `/` or a prose-file suffix tells the two
    apart: option names carry spaces, colons, and dots, never either.
    """
    if not isinstance(value, str) or not value:
        return False
    return "/" in value or value.endswith(_BOGUS_OBJECTIVE_SUFFIXES)


def issue_invalidate_bogus_objectives(
    fmt: str = "text",
    log_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Retire the pre-#111 verdicts that logged a source path as the Objective.

    One-off cleanup, idempotent: every prepare-objective verdict whose label is
    a source ref gains one `invalidation` record, appended — the log is never
    rewritten. The evaluation harness then excludes those verdicts from scoring
    (without this, the old path labels would conflict with every future real
    label under the shared decision id, and the objective judgment could never
    be scored). Linked overrides retire with their verdict; they were never
    scored. A rerun appends nothing: already-invalidated verdicts are skipped,
    so an interrupted run resumes cleanly.
    """
    log = _fleet_commons("jev_log")
    base = log_dir or log.log_dir()
    decision_id = f"{_SUGGEST_DECISION_PREFIX}:{triage_suggest.QUESTION_OBJECTIVE}"
    records, skipped = log.read_verdicts(base)
    retired = {
        record.get("verdict_hash")
        for record in records
        if record.get("kind") == "invalidation"
    }
    bogus = [
        record
        for record in records
        if record.get("kind") == "verdict"
        and record.get("decision_id") == decision_id
        and _is_bogus_objective_label(record.get("label"))
    ]
    targets = {
        record["verdict_hash"]
        for record in bogus
        if isinstance(record.get("verdict_hash"), str)
    }
    linked_overrides = sum(
        1
        for record in records
        if record.get("kind") == "override" and record.get("verdict_hash") in targets
    )
    fresh = [record for record in bogus if record.get("verdict_hash") not in retired]
    invalidated: list[str] = []
    if not dry_run:
        for verdict in fresh:
            if not isinstance(verdict.get("verdict_hash"), str):
                continue
            log.record_invalidation(
                verdict_hash=verdict["verdict_hash"],
                reason=(
                    f"pre-#111 prepare recorded the source ref {verdict.get('label')!r} "
                    "as the operator's Objective; no operator choice existed"
                ),
                directory=base,
            )
            invalidated.append(verdict["verdict_hash"])
    result = {
        "log": str(base / log.VERDICT_FILENAME),
        "bogus_verdicts": len(bogus),
        "linked_overrides": linked_overrides,
        "already_invalidated": len(bogus) - len(fresh),
        "invalidated": invalidated if not dry_run else [v.get("verdict_hash") for v in fresh],
        "dry_run": dry_run,
        "skipped_lines": skipped,
    }
    if fmt == "json":
        _out(result, fmt)
    else:
        print(f"Verdict log: {result['log']}")
        print(f"Bogus prepare-objective verdicts: {len(bogus)}")
        print(f"Linked overrides retiring with them: {linked_overrides}")
        if dry_run:
            print(f"Would invalidate: {len(fresh)} (dry run — nothing was appended)")
        else:
            print(f"Invalidated now: {len(invalidated)}")
        if result["already_invalidated"]:
            print(f"Already invalidated: {result['already_invalidated']}")
        if skipped:
            print(f"Unreadable lines skipped: {skipped}")
    return result


def _known_template_names() -> list[str]:
    return [f"{issue_type}.yml" for issue_type in _ISSUE_TYPES]


def _repo_missing_labels(repo: str, required_labels: list[str]) -> list[str]:
    existing_raw = _rest_list_paginated(f"/repos/{ORG}/{repo}/labels")
    existing = {label.get("name") for label in existing_raw if isinstance(label, dict)}
    return [label for label in required_labels if label not in existing]


def _repo_missing_templates(repo: str) -> list[str]:
    template_names = _known_template_names()
    try:
        existing_raw = _rest_get(f"/repos/{ORG}/{repo}/contents/.github/ISSUE_TEMPLATE")
    except ApiNotFoundError:
        return template_names
    existing = {template.get("name") for template in existing_raw if isinstance(template, dict)}
    return [template for template in template_names if template not in existing]


def _project_mapping_contains_repo(config: dict[str, Any], repo: str, project_name: str) -> bool:
    projects = config.get("project_mappings", {}).get("projects", {})
    project = projects.get(project_name, {})
    return repo in project.get("repositories", [])


def _mapping_update_target() -> tuple[Path, Path, str, str | None]:
    sdlc_path = get_sdlc_path()
    external = sdlc_path / "config" / "project-mappings.json"
    if external.exists():
        return external, sdlc_path, "infiquetra-sdlc", None
    warning = (
        "No external infiquetra-sdlc project-mappings.json found; updating vendored "
        "mission-control mapping instead."
    )
    repo_root = Path(__file__).resolve().parents[3]
    return _VENDORED_PROJECT_MAPPINGS_PATH, repo_root, "infiquetra-agent-plugins", warning


def _write_mapping_update(mapping_path: Path, repo: str, project_name: str) -> None:
    data = json.loads(mapping_path.read_text(encoding="utf-8"))
    projects = data.setdefault("projects", {})
    if project_name not in projects:
        raise RuntimeError(f"Project {project_name!r} not found in {mapping_path}")
    repositories = projects[project_name].setdefault("repositories", [])
    if repo not in repositories:
        repositories.append(repo)
        projects[project_name]["repositories"] = sorted(repositories)
    mapping_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _run_git_command(args: list[str], cwd: Path) -> str:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"{args[0]} failed")
    return result.stdout.strip()


def _open_mapping_pr(repo: str, project_name: str) -> str:
    mapping_path, worktree_root, gh_repo, warning = _mapping_update_target()
    if warning:
        _warn(warning)
    branch = (
        f"sdlc-map-{_safe_slug(repo)}-{_safe_slug(project_name)}-"
        f"{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}"
    )
    rel_mapping_path = mapping_path.relative_to(worktree_root)
    with tempfile.TemporaryDirectory(prefix="sdlc-mapping-") as tmp_parent:
        temp_worktree = Path(tmp_parent) / "repo"
        _run_git_command(
            ["git", "worktree", "add", "-b", branch, str(temp_worktree), "HEAD"],
            cwd=worktree_root,
        )
        try:
            _write_mapping_update(temp_worktree / rel_mapping_path, repo, project_name)
            _run_git_command(["git", "add", str(rel_mapping_path)], cwd=temp_worktree)
            _run_git_command(
                ["git", "commit", "-m", f"chore(sdlc): map {repo} to {project_name}"],
                cwd=temp_worktree,
            )
            _run_git_command(["git", "push", "-u", "origin", branch], cwd=temp_worktree)
            return _gh(
                [
                    "pr",
                    "create",
                    "--repo",
                    f"{ORG}/{gh_repo}",
                    "--title",
                    f"chore(sdlc): map {repo} to {project_name}",
                    "--body",
                    f"Adds `{repo}` to the `{project_name}` project mapping for mission-control routing.",
                ]
            )
        finally:
            try:
                _run_git_command(
                    ["git", "worktree", "remove", "--force", str(temp_worktree)], cwd=worktree_root
                )
            except RuntimeError as e:
                _warn(f"Could not remove temporary mapping worktree {temp_worktree}: {e}")


def _issue_body_for_github(issue: PreparedIssue) -> str:
    _, clean_body = _strip_frontmatter_and_title(issue.body)
    return clean_body.strip() + "\n"


def _create_github_issue(issue: PreparedIssue) -> tuple[str, int]:
    args = [
        "issue",
        "create",
        "--repo",
        f"{ORG}/{issue.repo}",
        "--title",
        issue.title,
        "--body",
        _issue_body_for_github(issue),
    ]
    if issue.labels:
        args.extend(["--label", ",".join(issue.labels)])
    url = _gh(args).strip()
    match = re.search(r"/issues/(\d+)\b", url)
    if not match:
        raise RuntimeError(f"Could not parse created issue number from gh output: {url!r}")
    return url, int(match.group(1))


def _append_created_issue_to_draft(draft_path: Path, url: str, number: int) -> None:
    text = draft_path.read_text(encoding="utf-8").rstrip()
    created_at = datetime.now(UTC).isoformat()
    marker = "\n\n## Created Issue\n"
    if marker in text:
        text = text.split(marker, 1)[0].rstrip()
    text += f"{marker}\n- URL: {url}\n- Number: {number}\n- Created at: {created_at}\n"
    draft_path.write_text(text + "\n", encoding="utf-8")


def _update_sidecar_state(draft_path: Path, updates: dict[str, Any]) -> None:
    sidecar_path = draft_path.with_suffix(".json")
    payload = json.loads(sidecar_path.read_text(encoding="utf-8"))
    payload.update(updates)
    payload["updated_at"] = datetime.now(UTC).isoformat()
    sidecar_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _read_sidecar_payload(draft_path: Path) -> dict[str, Any]:
    sidecar_path = draft_path.with_suffix(".json")
    payload = json.loads(sidecar_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError(f"Prepared issue sidecar {sidecar_path} not JSON object")
    return cast(dict[str, Any], payload)


def _prepared_project_item_exists(
    project_name: str, repo: str, number: int, config: dict[str, Any]
) -> bool:
    project_number = get_project_config(config, project_name)["number"]
    _, items = get_project_items(project_number)
    return any(
        item.get("content", {}).get("number") == number
        and item.get("content", {}).get("repository", {}).get("name") == repo
        for item in items
    )


def _post_create_pending_state(draft_path: Path) -> dict[str, Any] | None:
    payload = _read_sidecar_payload(draft_path)
    if payload.get("state") != "post_create_pending":
        return None
    url = str(payload.get("created_issue_url") or "")
    number = payload.get("created_issue_number")
    if not url or not isinstance(number, int):
        raise RuntimeError("Prepared issue post-create state is missing created issue URL/number")
    remaining = payload.get("remaining_steps")
    if not isinstance(remaining, list) or not all(isinstance(step, str) for step in remaining):
        remaining = ["board-add", "status"]
    return {
        "created_issue_url": url,
        "created_issue_number": number,
        "remaining_steps": remaining,
        "mapping_pr_url": payload.get("mapping_pr_url"),
        "pending_mapping": payload.get("pending_mapping", False),
        "mutation_summary": payload.get("mutation_summary", []),
        "created_at": payload.get("created_at") or datetime.now(UTC).isoformat(),
    }


def _read_sidecar_approval_state(draft_path: Path) -> str | None:
    """Read just the U11 `approval_state` from a draft's sidecar.

    Focused reader (the gate enforcement in issue_create_prepared needs only
    this one field; PreparedIssue deliberately doesn't carry it). Returns None
    when absent — i.e. legacy drafts predating the gate, which proceed unblocked.
    """
    sidecar_path = draft_path.with_suffix(".json")
    payload = json.loads(sidecar_path.read_text(encoding="utf-8"))
    value = payload.get("approval_state")
    return str(value) if value is not None else None


def _build_mutation_plan(issue: PreparedIssue, config: dict[str, Any]) -> MutationPlan:
    if not issue.draft_path:
        raise RuntimeError("Prepared issue is missing draft_path")
    steps: list[MutationStep] = []
    missing_labels = _repo_missing_labels(issue.repo, issue.labels)
    missing_templates = _repo_missing_templates(issue.repo)
    mapping_missing = not _project_mapping_contains_repo(config, issue.repo, issue.project)

    if missing_labels:
        steps.append(
            MutationStep("deploy-labels", f"Deploy missing labels: {', '.join(missing_labels)}")
        )
    if missing_templates:
        steps.append(
            MutationStep(
                "deploy-templates", f"Deploy missing templates: {', '.join(missing_templates)}"
            )
        )
    if mapping_missing:
        steps.append(
            MutationStep(
                "mapping-pr",
                f"Open mapping PR for {issue.repo} -> {issue.project}",
            )
        )
    steps.extend(
        [
            MutationStep("issue", f"Create {issue.issue_type} in {ORG}/{issue.repo}"),
            MutationStep("board-add", f"Add issue to {issue.project}"),
            MutationStep("set-stage", f"Set Stage to {issue.stage}"),
            MutationStep("set-status", f"Set Status to {issue.status}"),
            MutationStep("mark-draft", "Record created issue on draft and sidecar"),
        ]
    )
    return MutationPlan(
        draft_path=issue.draft_path,
        repo=issue.repo,
        issue_type=issue.issue_type,
        team=issue.team,
        project=issue.project,
        status=issue.status,
        steps=steps,
        mapping_missing=mapping_missing,
    )


def _print_mutation_plan(plan: MutationPlan) -> None:
    print("\nMutation plan:")
    for step in plan.steps:
        print(f"  - {step.action}: {step.detail}")


def issue_create_prepared(
    draft_path: Path,
    fmt: str,
    auto_confirm: bool = False,
    override_mapping: bool = False,
    skip_approval: bool = False,
) -> dict[str, Any]:
    issue = _read_prepared_issue(draft_path)
    readiness = _readiness_for_prepared_issue(issue)
    if not readiness.passed:
        if fmt == "json":
            _out({"created": False, "readiness": asdict(readiness)}, fmt)
        else:
            print("Prepared issue is blocked:")
            for gap in readiness.blocking_gaps:
                print(f"  - {gap}")
        raise RuntimeError("Prepared issue has blocking readiness gaps")

    # Enforce the U11 human gate (FIX 1): a draft sitting in
    # `needs_operator_approval` is NOT created until an operator approves it (via
    # `issue approve`) or explicitly overrides with --skip-approval. An
    # `approved` draft proceeds. A None approval_state is split into two cases
    # below: a sidecar still in `blocked` with None is the W10 R3b fill-in
    # recovery — the author repaired the draft file until readiness passed —
    # and that repaired-blocked draft must STILL enter the gate (F-1, sdlc#91
    # CR c1): it is promoted to needs_operator_approval and refused. A sidecar
    # in `ready_to_create` with None is a true pre-U11 legacy draft and
    # proceeds unchanged — back-compatible, do NOT newly block None.
    approval_state = _read_sidecar_approval_state(draft_path)
    # CR c2 F-1: the stamp and the bypass are SEPARATE decisions.
    # --skip-approval means "bypass the gate for THIS invocation" — it must not
    # also mean "never record that a gate is owed". A still-blocked None
    # sidecar is therefore stamped into the gate EVEN WHEN skip_approval is
    # True: the gate check below then honors --skip-approval for this call
    # only, so the durable record survives a run that stops early (e.g. an
    # unmapped repo writes mapping_pending with the stamp intact) and a LATER
    # create without the flag still refuses. Without the stamp, fill-in +
    # --skip-approval + mapping_pending + a later mapped create created the
    # issue on a None fall-through.
    if approval_state is None:
        sidecar_state = _read_sidecar_payload(draft_path).get("state")
        if sidecar_state == _PREPARE_STATE_BLOCKED:
            # The draft started blocked (typically: `issue prepare` without a
            # Stage — CLI prepare has no --stage flag by settled R3b) and was
            # repaired by editing the draft file. The human gate applies:
            # promote the sidecar and refuse unless --skip-approval covers
            # this invocation.
            _update_sidecar_state(
                draft_path,
                {"state": _PREPARE_STATE_READY, "approval_state": _APPROVAL_NEEDS_OPERATOR},
            )
            approval_state = _APPROVAL_NEEDS_OPERATOR

    if approval_state == _APPROVAL_NEEDS_OPERATOR and not skip_approval:
        message = (
            f"Prepared draft awaits operator approval; run "
            f"`issue approve {draft_path}` first, or pass --skip-approval."
        )
        if fmt == "json":
            _out({"created": False, "reason": "needs_operator_approval"}, fmt)
        else:
            print(message)
        raise RuntimeError(message)

    config = load_config()
    plan = _build_mutation_plan(issue, config)
    plan_payload = asdict(plan)
    if fmt != "json":
        _print_mutation_plan(plan)

    if not auto_confirm:
        confirm = _safe_input("Apply this mutation plan? (y/N): ")
        if confirm is None or confirm.lower() not in ("y", "yes"):
            result = {"created": False, "reason": "declined"}
            if fmt == "json":
                _out({**result, "mutation_plan": plan_payload}, fmt)
            else:
                print("No mutations applied.")
            return result

    resume_state = _post_create_pending_state(draft_path)
    mapping_pr_url: str | None = None

    if resume_state:
        url = str(resume_state["created_issue_url"])
        number = int(resume_state["created_issue_number"])
        remaining_steps = list(resume_state["remaining_steps"])
        # W10 legacy-sidecar migration: a post_create_pending sidecar whose
        # remaining lifecycle steps carry no "stage" token predates the two-field
        # Intake exit and still owes the Stage write. Stage goes before Status
        # (KTD1a); `flow_set_field` is idempotent for Stage/Status, so the
        # rewrite on a resumed Status-failure sidecar stays safe (sdlc#91 R5).
        if "stage" not in remaining_steps and remaining_steps:
            insert_at = (
                remaining_steps.index("status")
                if "status" in remaining_steps
                else len(remaining_steps)
            )
            remaining_steps.insert(insert_at, "stage")
        mapping_pr_url = (
            str(resume_state["mapping_pr_url"]) if resume_state.get("mapping_pr_url") else None
        )
        pending_mapping = bool(resume_state.get("pending_mapping"))
        created_at = str(resume_state["created_at"])
        mutation_summary = resume_state.get("mutation_summary") or [
            asdict(step) for step in plan.steps
        ]
    else:
        labels_missing = any(step.action == "deploy-labels" for step in plan.steps)
        templates_missing = any(step.action == "deploy-templates" for step in plan.steps)
        if labels_missing:
            labels_deploy(issue.repo, fmt="text")
        if templates_missing:
            rollout_deploy_templates(issue.repo, fmt="text")

        if plan.mapping_missing:
            mapping_pr_url = _open_mapping_pr(issue.repo, issue.project)
            if not override_mapping:
                _update_sidecar_state(
                    draft_path,
                    {
                        "state": "mapping_pending",
                        "mapping_pr_url": mapping_pr_url,
                        "pending_mapping": {"repo": issue.repo, "project": issue.project},
                    },
                )
                if fmt != "json":
                    print(f"Mapping PR opened; issue creation stopped: {mapping_pr_url}")
                result = {"created": False, "mapping_pr_url": mapping_pr_url}
                if fmt == "json":
                    _out({**result, "mutation_plan": plan_payload}, fmt)
                return result

        url, number = _create_github_issue(issue)
        created_at = datetime.now(UTC).isoformat()
        mutation_summary = [asdict(step) for step in plan.steps]
        pending_mapping = bool(mapping_pr_url and override_mapping)
        remaining_steps = ["board-add", "stage", "status"]
        _append_created_issue_to_draft(draft_path, url, number)
        _update_sidecar_state(
            draft_path,
            {
                "state": "post_create_pending",
                "created_issue_url": url,
                "created_issue_number": number,
                "created_at": created_at,
                "remaining_steps": remaining_steps,
                "mutation_summary": mutation_summary,
                "mapping_pr_url": mapping_pr_url,
                "pending_mapping": pending_mapping,
            },
        )

    try:
        if "board-add" in remaining_steps:
            if _prepared_project_item_exists(issue.project, issue.repo, number, config):
                remaining_steps = [step for step in remaining_steps if step != "board-add"]
            else:
                board_add(
                    issue.repo,
                    number,
                    fmt="text",
                    config=config,
                    project_name=issue.project,
                    strict=True,
                )
                remaining_steps = [step for step in remaining_steps if step != "board-add"]
            _update_sidecar_state(draft_path, {"remaining_steps": remaining_steps})

        if "stage" in remaining_steps:
            # Readiness already refused any draft with a missing or empty Stage,
            # so the authored value is present by the time this write runs.
            assert issue.stage is not None
            flow_set_field(issue.project, issue.repo, number, "Stage", issue.stage, fmt="text")
            remaining_steps = [step for step in remaining_steps if step != "stage"]
            _update_sidecar_state(draft_path, {"remaining_steps": remaining_steps})

        if "status" in remaining_steps:
            flow_set_field(issue.project, issue.repo, number, "Status", issue.status, fmt="text")
            remaining_steps = [step for step in remaining_steps if step != "status"]
            _update_sidecar_state(draft_path, {"remaining_steps": remaining_steps})
    except Exception as e:
        _update_sidecar_state(
            draft_path,
            {
                "state": "post_create_pending",
                "created_issue_url": url,
                "created_issue_number": number,
                "created_at": created_at,
                "remaining_steps": remaining_steps,
                "mutation_summary": mutation_summary,
                "mapping_pr_url": mapping_pr_url,
                "pending_mapping": pending_mapping,
            },
        )
        remaining = ", ".join(remaining_steps) or "none"
        raise RuntimeError(
            f"Created issue {url}, but post-create steps failed: {e}. Remaining steps: {remaining}."
        ) from e

    _update_sidecar_state(
        draft_path,
        {
            "state": "created",
            "created_issue_url": url,
            "created_issue_number": number,
            "created_at": created_at,
            "remaining_steps": [],
            "mutation_summary": mutation_summary,
            "mapping_pr_url": mapping_pr_url,
            "pending_mapping": pending_mapping,
        },
    )
    result = {"created": True, "url": url, "number": number, "mapping_pr_url": mapping_pr_url}
    if fmt == "json":
        _out({**result, "mutation_plan": plan_payload}, fmt)
    else:
        print(f"Created issue: {url}")
    return result


def _set_draft_approval_state(draft_path: Path, approval_state: str) -> None:
    """Rewrite the `approval_state:` front-matter line on the draft markdown.

    The approval state lives in BOTH the draft front-matter and the sidecar so
    the human gate survives whichever artifact an operator looks at. This keeps
    the front-matter in lockstep when batch approval transitions the sidecar.
    """
    text = draft_path.read_text(encoding="utf-8")
    metadata, _ = _parse_draft_frontmatter(text)
    line = f"approval_state: {approval_state}"
    if "approval_state" in metadata:
        # Replace the existing line in place (front-matter only, before body).
        end = text.find("\n---\n", 4)
        if end == -1:
            # Opening `---` but no closing fence: never split a malformed draft
            # (matches _parse_draft_frontmatter's contract). Safe no-op.
            return
        head, tail = text[:end], text[end:]
        head = re.sub(r"(?m)^approval_state:.*$", line, head)
        draft_path.write_text(head + tail, encoding="utf-8")
        return
    if not text.startswith("---\n"):
        # No front-matter to edit (defensive): nothing durable to rewrite.
        return
    end = text.find("\n---\n", 4)
    if end == -1:
        # Opening `---` but no closing fence: refuse to truncate. Safe no-op.
        return
    draft_path.write_text(text[:end] + f"\n{line}" + text[end:], encoding="utf-8")


def prepared_approve_batch(draft_paths: list[Path], fmt: str = "text") -> dict[str, Any]:
    """Approve multiple prepared drafts at once (U11 batch approval).

    Transitions each draft's `approval_state` from `needs_operator_approval` ->
    `approved` in both the sidecar and the draft front-matter. This is the human
    gate clearing a batch of compiled cards for creation.

    Per-draft fault isolated: a missing/malformed/non-gate draft is reported in
    `skipped` and the rest of the batch still proceeds. Approving an
    already-`approved` draft is a no-op — it is SKIPPED ("already approved") and
    its `approved_at`/`updated_at` are preserved, not rewritten.

    Self-defending: readiness is RECONSTRUCTED from disk (re-run the validator
    on the on-disk body) before approving, so a hand-edited / forged sidecar that
    claims `needs_operator_approval` over a body that fails validation cannot be
    pushed to `approved`.
    """
    approved: list[str] = []
    skipped: list[dict[str, str]] = []
    for draft_path in draft_paths:
        sidecar_path = draft_path.with_suffix(".json")
        if not sidecar_path.exists():
            skipped.append({"draft": str(draft_path), "reason": "missing sidecar"})
            continue
        try:
            sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            skipped.append({"draft": str(draft_path), "reason": f"malformed sidecar: {e}"})
            continue
        current = sidecar.get("approval_state")
        if current == _APPROVAL_APPROVED:
            skipped.append({"draft": str(draft_path), "reason": "already approved"})
            continue
        if current not in _APPROVABLE_APPROVAL_STATES:
            skipped.append({"draft": str(draft_path), "reason": f"approval_state is {current!r}"})
            continue
        # Re-derive readiness from the on-disk draft so a tampered sidecar can't
        # smuggle an unvalidated body past the gate. _read_prepared_issue raises
        # on a malformed/conflicting draft — treat that as a skip, not an abort.
        try:
            issue = _read_prepared_issue(draft_path)
            readiness = _readiness_for_prepared_issue(issue)
        except RuntimeError as e:
            skipped.append({"draft": str(draft_path), "reason": f"unreadable draft: {e}"})
            continue
        if not readiness.passed:
            skipped.append({"draft": str(draft_path), "reason": "fails validation"})
            continue
        _update_sidecar_state(
            draft_path,
            {
                "approval_state": _APPROVAL_APPROVED,
                "approved_at": datetime.now(UTC).isoformat(),
            },
        )
        _set_draft_approval_state(draft_path, _APPROVAL_APPROVED)
        approved.append(str(draft_path))

    result = {"approved": approved, "skipped": skipped}
    if fmt == "json":
        _out(result, fmt)
    else:
        print(f"Approved {len(approved)} prepared draft(s).")
        for path in approved:
            print(f"  - APPROVED: {path}")
        for entry in skipped:
            print(f"  - SKIPPED ({entry['reason']}): {entry['draft']}")
    return result


def _read_prepare_source(
    source_parts: list[str],
    source_file: str | None,
    from_ref: str | None = None,
) -> str:
    source, _ = _resolve_prepare_source(source_parts, source_file, from_ref)
    return source


def _safe_input(prompt: str) -> str | None:
    """Wrap `input()` to handle EOF (Ctrl+D) and KeyboardInterrupt (Ctrl+C)
    uniformly: return None instead of raising. Saves ~24 lines of repeated
    try/except boilerplate across the prompt helpers + makes the contract
    "what does Ctrl+D do here?" trivially answerable."""
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return None


def _select_issue_type(default: str | None = None) -> str:
    """Decision-tree prompt for the five issue types. Returns the chosen
    type. `default` overrides the built-in 'capability' default if set."""
    print("\nIssue Type Selection")
    print("=" * 40)
    print("Decision tree:")
    print("  1. Broken functionality? -> DEFECT")
    print("  2. New end-to-end deployable functionality? -> CAPABILITY")
    print("  3. Improving existing functionality? -> ENHANCEMENT")
    print("  4. Researching or investigating? -> EXPLORATION")
    print("  5. Updating documentation? -> CONTEXT UPDATE")
    print("  Objective is a project field plus scorecard, not an issue type.")
    print()
    fallback = default if default in _ISSUE_TYPES else "capability"
    answer = _safe_input(f"Select type (or press Enter for '{fallback}'): ")
    if answer is None:
        return fallback
    choice = answer.lower()
    return choice if choice in _ISSUE_TYPES else fallback


_PARENT_REF_RE = re.compile(r"^\s*([\w.-]+)#(\d+)\s*$")


def _prompt_parent_issue() -> tuple[str, int] | None:
    """Prompt for an optional decomposition parent.

    Returns ``(parent_repo, parent_number)`` for a supplied reference or
    ``None`` for a top-level card. Blank input defaults to no parent.
    """
    print("\nParent linkage is optional and only represents real decomposition.")
    print("Paste a parent ref like 'campps-context-library#42', or press Enter for none.")
    raw = _safe_input("Parent issue? (no/yes/<repo#N>) [no]: ")
    if raw is None:
        return None  # Ctrl+D / Ctrl+C → treat as no-parent
    answer = raw.lower()

    if answer in ("", "no", "n", "skip", "-"):
        return None
    if answer in ("yes", "y"):
        # Operator confirmed but didn't paste a ref — re-prompt for the ref
        ref = _safe_input("Parent ref (e.g., campps-context-library#42): ")
        if ref is None:
            return None
        match = _PARENT_REF_RE.match(ref)
    else:
        match = _PARENT_REF_RE.match(raw)

    if not match:
        _warn(
            "Couldn't parse parent ref. Expected '<repo>#<number>'. "
            "Continuing as free-floating (no parent)."
        )
        return None
    return match.group(1), int(match.group(2))


def _project_field_options(project_name: str, field_name: str) -> list[str] | None:
    """Look up the option names for a project single-select field, or
    return None if the field doesn't exist on the project. Used for
    per-project schema discovery — silently skip prompts for fields the
    operator's project doesn't expose."""
    try:
        field = _resolve_project_field(project_name, field_name)
    except RuntimeError:
        return None
    return [o.get("name", "") for o in field.get("options", [])]


def _prompt_choice(
    label: str,
    options: list[str] | None,
    default: str | None = None,
) -> str | None:
    """Generic field-value prompt.

    Two distinct semantics:
      - `options is None`  → the field doesn't exist on this project at all.
                              Skip silently (return None) — caller wanted
                              per-project schema discovery.
      - `options == []`    → the field exists but has no options yet.
                              Skip with a hint — accepting freeform input
                              would create a useless reference; the operator
                              should add options to the field first.
      - `options == [...]` → normal prompt with options listed.

    Operator can press Enter for default (if default is in options),
    type a value matching one of the options, or type '-' to skip.
    """
    if options is None:
        return None
    if not options:  # empty list — field exists but no options
        _warn(
            f"  {label}: field exists on the project but has no options yet. "
            f"Add options via the GH Projects UI or `gh project field-edit` "
            f"before this prompt can offer values. Skipping."
        )
        return None
    options_display = ", ".join(options)
    if default and default in options:
        prompt = f"  {label} [{default}] (options: {options_display}; '-' to skip): "
    else:
        prompt = f"  {label} (options: {options_display}; '-' to skip): "
    answer = _safe_input(prompt)
    if answer is None:
        return None
    if answer == "-" or answer.lower() in ("skip", "no"):
        return None
    if not answer:
        return default if default and default in options else None
    if answer not in options:
        _warn(
            f"'{answer}' not in {label} options ({options_display}); "
            f"skipping. Use `flow field-options --field {label}` to see "
            f"current options. If you need a new option, add it via the "
            f"GH Projects UI or `gh project field-edit` — `flow set-field` "
            f"will fail with the same not-in-options error otherwise."
        )
        return None
    return answer


def _open_gh_issue_create_web(repo: str, issue_type: str) -> None:
    """Open the gh web flow for the operator to fill the body. Returns
    nothing — the operator submits in the browser, then pastes back the
    issue number to the next prompt. We don't try to capture stdout from
    `gh issue create --web` because gh's behavior with --web differs
    across versions + operator may take arbitrary time in the browser."""
    print(f"\nOpening browser to create {issue_type} issue in {ORG}/{repo}.")
    print("Fill the form + submit. We'll capture the issue number after.\n")
    try:
        subprocess.run(
            [
                "gh",
                "issue",
                "create",
                "--repo",
                f"{ORG}/{repo}",
                "--template",
                f"{issue_type}.yml",
                "--web",
            ],
            check=False,  # operator may close the tab without submitting
        )
    except FileNotFoundError:
        _error("gh CLI not found.")
        raise


def _prompt_issue_number(repo: str) -> int | None:
    """After the browser flow, ask for the new issue number. Operator can
    paste a URL ('https://github.com/foo/bar/issues/42') or just the
    number. Return None if the operator skips (e.g., closed the browser
    without submitting). PR URLs are intentionally rejected — sub-issue
    linking and project field assignment work on issues, not PRs."""
    answer = _safe_input(
        f"\nIssue number that was created in {repo} (or paste URL; Enter to skip metadata): "
    )
    if not answer:
        return None
    # Try to extract a trailing /issues/N or a bare integer (#42 / 42).
    # The /issues/ branch matches the URL form; the bare-int branch is
    # anchored (`^#?(\d+)$`) so a pasted /pull/N URL won't accidentally
    # match the bare-int side.
    match = re.search(r"/issues/(\d+)\b|^#?(\d+)$", answer)
    if match:
        return int(match.group(1) or match.group(2))
    _warn(f"Couldn't parse issue number from {answer!r}; skipping metadata.")
    return None


def _gate_created_issue_body(repo: str, issue_number: int, issue_type: str, fmt: str) -> bool:
    """Gate post-create metadata on the card contract. Returns True to proceed.

    `issue create-prepared` has always refused to create a draft with blocking
    readiness gaps (`RuntimeError: Prepared issue has blocking readiness gaps`).
    The interactive path had no equivalent: it opened the browser template, took
    the pasted issue number, and applied labels + board membership with no body
    check at all. A blank or half-filled template therefore landed on the board
    wearing exactly the same labels as a conformant card, which is the single
    most direct generator of board inconsistency.

    Scope: only the contract-bearing types carry the card contract.
    `exploration` and `context-update` ship deliberately different field sets and
    are not validated here — validating them would reject correct cards.

    Failure is a stop, not a veto: the operator is shown the specific gaps and
    must opt in explicitly (default no). Declining leaves the issue without
    labels or board membership, which is recoverable and visible; silently
    carding a malformed issue is neither. A fetch failure is not treated as a
    validation failure — an API hiccup should not strand a good issue.
    """
    if issue_type not in _CONTRACT_ISSUE_TYPES:
        return True

    issue_ref = f"{repo}#{issue_number}"
    try:
        data = _rest_get(f"repos/{ORG}/{repo}/issues/{issue_number}")
    except RuntimeError as e:
        _warn(f"Could not fetch {issue_ref} to validate it ({e}); applying metadata unchecked.")
        return True

    body = data.get("body") or ""
    is_valid, errors = (
        (False, ["Issue has empty body"])
        if not body.strip()
        else validate_card_body_for_context(
            body,
            issue_type,
            None,
            labels=_issue_label_names(data),
            title=data.get("title") or "",
        )
    )
    if is_valid:
        return True

    if fmt == "json":
        _out({"valid": False, "errors": errors, "issue": issue_ref, "metadata_applied": False}, fmt)
        return False

    print(f"\nINVALID: {issue_ref} does not satisfy the card contract:")
    for err in errors:
        print(f"   - {err}")
    print(
        f"\nFix the body first:  gh issue edit {issue_number} --repo {ORG}/{repo}\n"
        f"Then card it:        sdlc_manager.py flow validate-card "
        f"--repo {repo} --number {issue_number}"
    )
    answer = _safe_input("\nApply labels and board membership anyway? (y/N): ")
    if (answer or "").strip().lower() in ("y", "yes"):
        _warn(f"Proceeding with a card that fails the contract: {issue_ref}")
        return True
    print("Metadata not applied. The issue exists but is not on a board.")
    return False


def _apply_post_create_metadata(
    repo: str,
    issue_number: int,
    issue_type: str,
    project_name: str | None,
    parent: tuple[str, int] | None,
    field_values: dict[str, str],
    fmt: str,
) -> None:
    """Apply the post-create metadata steps. Each step is logged and
    isolated — failures in one don't abort the others.

    Steps execute IN ORDER (later steps depend on earlier ones):
      1. Apply the canonical type labels
      2. Add the issue to the project board (`board_add`) — required
         before step 3 can target the project item
      3. Set each project field value via `flow_set_field` — depends on
         step 2 having created the project item
      4. Link as a sub-issue under `parent` via `flow_link_sub_issue`

    Steps 2-3 require `project_name` to be set; step 1 always runs;
    step 4 requires `parent`."""
    if issue_type not in _ISSUE_TYPES:
        raise RuntimeError(
            f"Unknown or retired issue type {issue_type!r}; expected one of {', '.join(_ISSUE_TYPES)}"
        )

    issue_ref = f"{repo}#{issue_number}"
    print(f"\nApplying metadata to {issue_ref}...")
    # Cache config once — saves a load_config() round-trip on board_add.
    # (flow_set_field internally re-loads; a global lru_cache on
    # load_config would address that more cleanly, deferred to follow-up.)
    cached_config = load_config()

    # 1. Type labels. The browser template applies these when it prefills, but
    # `gh issue create --template ... --web` does not always prefill, so a card
    # could previously land with no type label at all — this path only ever
    # guaranteed the retired Hermes dispatch marker. Applying the canonical set
    # is idempotent when the template already did it.
    labels = _ISSUE_TYPE_LABELS.get(issue_type, [])
    if labels:
        try:
            _gh(
                [
                    "issue",
                    "edit",
                    str(issue_number),
                    "--repo",
                    f"{ORG}/{repo}",
                    "--add-label",
                    ",".join(labels),
                ]
            )
            print(f"  ✓ Applied labels `{'`, `'.join(labels)}`")
        except GhApiError as e:
            _warn(f"  ✗ Could not apply type labels: {e}")

    # 2. Add to project board
    if project_name:
        try:
            board_add(repo, issue_number, fmt, config=cached_config)
        except RuntimeError as e:
            _warn(f"  ✗ board add failed: {e}")

    # 3. Project field values (Initiative, Objective, Priority, Size, ...)
    for field_name, option in field_values.items():
        if not option or not project_name:
            continue
        try:
            flow_set_field(
                project_name,
                repo,
                issue_number,
                field_name,
                option,
                fmt="text",
            )
        except RuntimeError as e:
            _warn(f"  ✗ set {field_name}={option} failed: {e}")

    # 4. Sub-issue link (parent → child)
    if parent:
        parent_repo, parent_number = parent
        try:
            flow_link_sub_issue(parent_repo, parent_number, repo, issue_number, fmt="text")
        except RuntimeError as e:
            _warn(f"  ✗ sub-issue link failed: {e}")


def _prompt_paired_card(repo: str, issue_number: int) -> str | None:
    """Opt-in paired-card prompt. After a successful card create, ask
    if the operator wants a sibling card on another repo with similar
    scope. Returns the target repo name, or None to skip. Default is no
    — paired cards are useful for cross-service capabilities (e.g., a
    backend change with a paired Flutter app change) but not the common case.

    Phase C v1: only the target repo is captured. The browser flow on the
    sibling card is the right place for the operator to type the
    title/body. Earlier drafts collected `title_delta` / `body_delta`
    here but never applied them — a UX promise we don't keep. Implementing
    them properly requires a `gh issue edit --title --body` post-create
    step + careful handling of the existing template body; deferred to a
    follow-up if the need surfaces."""
    print(f"\nCreated {repo}#{issue_number}.")
    raw = _safe_input("Create a paired card on another repo with similar scope? (y/N): ")
    if raw is None:
        return None
    if raw.lower() not in ("y", "yes"):
        return None
    target_repo = _safe_input("  Target repo (e.g., campps-flutter-app): ")
    if not target_repo:
        return None
    return target_repo


def issue_create(
    repo: str,
    issue_type: str | None,
    fmt: str,
    parent_ref: str | None = None,
    skip_metadata: bool = False,
    _in_paired_card: bool = False,
) -> None:
    """Interactive issue creation with optional parent linkage and per-project schema
    aware, with capability-adaptive fields and paired-card flow.

    **Today's reality (2026-05-04)**: the Olympus project (#1) only exposes
    `Status` as a single-select field. Initiative, Objective, Capability
    Size, Business Value, Target Quarter are all "decided,
    not yet created" per Phase A carry-over #2. The per-project schema
    discovery silently skips prompts for missing fields, so today operators
    will see only the type, parent, Status, and confirm prompts. When the
    operator runs the field-creation runbook in
    `infiquetra-sdlc/docs/operations/operational-reference.md`, the
    additional prompts light up automatically.

    **`--web` flow caveat**: this calls `gh issue create --template <type>.yml --web`.
    `gh` accepts both flags but the `--template` may not always prefill
    the templated body in the browser tab (gh's `--web` URL generation
    varies). If the browser opens to a blank issue form, manually pick
    the `<type>` template from the GitHub UI's template chooser. This
    has been observed but not catalogued by gh version.

    Flow:
      1. Determine type (decision tree if not provided)
      2. Optional decomposition-parent prompt (default: none)
      3. Discover project the repo maps to (if any)
      4. Per-project schema discovery: which project fields exist?
      5. Prompt for field values, defaults from ~/.claude/sdlc-defaults.json
      6. Capability-adaptive: prompt for Size if type is capability and the project exposes the field
      7. Open `gh issue create --web` in browser; operator fills body
      8. Operator pastes back the issue number
      9. Apply the canonical type labels, project field values, sub-issue link
     10. Paired-card prompt (opt-in) — suppressed when called recursively
         (`_in_paired_card=True`) to prevent unbounded nesting

    Args:
      repo: target repo (without org)
      issue_type: optional pre-selected type; decision-tree prompt if None
      fmt: output format (passed to sub-helpers)
      parent_ref: optional pre-supplied 'repo#N' parent ref; skips the prompt
      skip_metadata: if True, just create the issue + skip post-create
        metadata application (useful for testing or scripted flows)
      _in_paired_card: private flag set when this call is the
        paired-card recursion. Suppresses the paired-card prompt at step 10
        so a chain of yes-yes-yes can't recurse indefinitely. Operators
        never set this directly."""
    defaults = load_user_defaults()

    # Step 1: determine type
    if issue_type is None:
        issue_type = _select_issue_type(default=defaults.get("default_type"))

    # Step 2: optional decomposition-parent prompt
    parent: tuple[str, int] | None = None
    if parent_ref:
        match = _PARENT_REF_RE.match(parent_ref)
        if match:
            parent = (match.group(1), int(match.group(2)))
        else:
            _warn(f"Couldn't parse --parent-ref={parent_ref!r}; treating as no-parent.")
    elif not skip_metadata:
        parent = _prompt_parent_issue()

    # Step 3: discover project for this repo
    config = load_config()
    projects = get_projects_for_repo(config, repo)
    project_name: str | None = None
    if projects:
        # Prefer the user's default_project if it's one of the matches.
        # No board is a hardcoded canonical default (KTD17): work is never
        # silently routed to a board the operator did not name.
        default_project = defaults.get("default_project")
        for p in projects:
            if default_project and p.get("name", "").lower() == default_project.lower():
                project_name = next(
                    (
                        k
                        for k, v in config.get("project_mappings", {}).get("projects", {}).items()
                        if v.get("number") == p.get("number")
                    ),
                    None,
                )
                break
        if not project_name:
            # Just use the first repo-mapped match (no implicit project-#1 default).
            project_name = next(
                iter(config.get("project_mappings", {}).get("projects", {}).keys()),
                None,
            )

    # Step 4 + 5: per-project schema discovery + field prompts
    field_values: dict[str, str] = {}
    if project_name and not skip_metadata:
        print(f"\nProject: {project_name}")
        # Initiative
        opts = _project_field_options(project_name, "Initiative")
        chosen = _prompt_choice("Initiative", opts, default=defaults.get("default_initiative"))
        if chosen:
            field_values["Initiative"] = chosen

        # Objective
        opts = _project_field_options(project_name, "Objective")
        chosen = _prompt_choice("Objective", opts, default=defaults.get("default_objective"))
        if chosen:
            field_values["Objective"] = chosen

        # Status (default Backlog or per-user default)
        opts = _project_field_options(project_name, "Status")
        chosen = _prompt_choice(
            "Status",
            opts,
            default=defaults.get("default_status") or "Backlog",
        )
        if chosen:
            field_values["Status"] = chosen

    # Step 6: capability-adaptive fields (only for capability AND
    # only when the project exposes the field)
    if issue_type in _CAPABILITY_ADAPTIVE_TYPES and project_name and not skip_metadata:
        for adaptive_field in (
            "Capability Size",
            "Business Value",
            "Target Quarter",
        ):
            opts = _project_field_options(project_name, adaptive_field)
            chosen = _prompt_choice(adaptive_field, opts, default=None)
            if chosen:
                field_values[adaptive_field] = chosen

    # Step 7: open browser
    print(f"\nReady to create {issue_type} in {ORG}/{repo}")
    if parent:
        print(f"  Parent: {parent[0]}#{parent[1]}")
    if field_values:
        for k, v in field_values.items():
            print(f"  {k}: {v}")
    print()

    if not skip_metadata:
        try:
            confirm = input("Open browser? (Y/n): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("Aborted.")
            return
        if confirm in ("n", "no"):
            print(
                f"\nRun manually: gh issue create --repo {ORG}/{repo} "
                f"--template {issue_type}.yml --web"
            )
            return

        _open_gh_issue_create_web(repo, issue_type)

        # Step 8: capture issue number
        issue_number = _prompt_issue_number(repo)
        if issue_number is None:
            print("Skipping post-create metadata.")
            return

        # Step 8a (W10, sdlc#91 R9): report the Intake-exit bypass as soon as a
        # real issue number exists — BEFORE the card-contract gate can return,
        # so a body-gate decline still leaves the bypass report on stdout
        # (F-3, sdlc#91 CR c1). The interactive path created the issue OUTSIDE
        # the prepared-issue exit, so the initialization of both lifecycle
        # fields did not run. Status may already carry an operator-chosen
        # value (the prompt above), so the report never claims Status is
        # unset. Reporting is the requirement — the path proceeds unchanged
        # (R10), and under the operator ruling there is no default Stage to
        # apply here: this path has no prepared draft carrying an
        # author-supplied one. Abort, decline-browser, no-number, and
        # --skip-metadata stay silent: no issue was created on those paths.
        print(
            f"\nNOTE: {repo}#{issue_number} was created outside the Intake exit. "
            "The prepared-issue initialization of both lifecycle fields (Stage, Status) "
            "did not run. Use `issue create-prepared` to create issues through the "
            "Intake exit."
        )

        # Step 8b: gate on the card contract before carding it. The prepared
        # path has always blocked here; this path never checked.
        if not _gate_created_issue_body(repo, issue_number, issue_type, fmt):
            return

        # Step 9: apply metadata
        _apply_post_create_metadata(
            repo,
            issue_number,
            issue_type,
            project_name,
            parent,
            field_values,
            fmt,
        )

        # (The bypass NOTE fired at Step 8a, before the card-contract gate
        # could return — see above.)

        # Step 10: paired-card prompt — suppressed in recursive call to
        # prevent unbounded nesting.
        if not _in_paired_card:
            target_repo = _prompt_paired_card(repo, issue_number)
            if target_repo:
                print(f"\nLaunching paired-card flow for {target_repo}...")
                # Recurse with the same type + parent to create a sibling card.
                # The recursive call gets _in_paired_card=True so its own
                # Step 10 is skipped (no chain-recursion).
                # We don't auto-link the two cards — the operator decides
                # whether they should be linked (e.g., as sibling sub-issues
                # of a common parent).
                issue_create(
                    target_repo,
                    issue_type,
                    fmt,
                    parent_ref=f"{parent[0]}#{parent[1]}" if parent else None,
                    _in_paired_card=True,
                )
    else:
        # skip_metadata path: just print the manual command
        print(
            f"Run manually: gh issue create --repo {ORG}/{repo} --template {issue_type}.yml --web"
        )


_AUDIT_PENDING = "<!-- security-audit:board-sync-pending -->"
_AUDIT_BATCH_SIZE = 8
_AUDIT_READBACK = """
query($item: ID!) {
  node(id: $item) {
    ... on ProjectV2Item {
      project { id }
      content { ... on Issue { id } }
      stage: fieldValueByName(name: "Stage") { ... on ProjectV2ItemFieldSingleSelectValue { optionId } }
      status: fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { optionId } }
      objective: fieldValueByName(name: "Objective") { ... on ProjectV2ItemFieldSingleSelectValue { optionId } }
      priority: fieldValueByName(name: "Priority") { ... on ProjectV2ItemFieldSingleSelectValue { optionId } }
    }
  }
}
"""


def _audit_sync(project_id: str, issue_id: str, options: dict) -> None:
    """Retry only idempotent board operations, never an issue or comment POST."""

    def sync_item() -> None:
        result = _graphql(
            QUERY_ADD_ITEM_TO_PROJECT, {"projectId": project_id, "contentId": issue_id}
        )
        item = result["addProjectV2ItemById"]["item"]
        for field, option in options.values():
            _set_project_field_value(project_id, field, option, item)
        node = _graphql(_AUDIT_READBACK, {"item": item["id"]}).get("node") or {}
        observed_project = (node.get("project") or {}).get("id")
        observed_issue = (node.get("content") or {}).get("id")
        if observed_project != project_id or observed_issue != issue_id:
            raise RuntimeError(
                f"Board readback did not return the expected issue and project for {issue_id}"
            )
        for name, (_, option) in options.items():
            if (node.get(name.lower()) or {}).get("optionId") != option["id"]:
                raise RuntimeError(f"Board readback mismatch for {name} on issue {issue_id}")

    _fleet_commons("retry_backoff").retry_with_backoff(
        sync_item,
        max_attempts=3,
        sleep=time.sleep,
        is_retryable=lambda exc: (
            isinstance(exc, ApiRateLimitedError)
            or (isinstance(exc, GhApiError) and exc.status_code in {429, 500, 502, 503, 504})
        ),
    )


def _audit_matches(repo: str, cards: list[audit_cards.AuditCard]) -> dict[str, dict]:
    wanted = {card.fingerprint for card in cards}
    matches: dict[str, dict] = {}
    for issue in _rest_list_paginated(f"repos/{repo}/issues?state=all"):
        if "pull_request" in issue:
            continue
        markers = audit_cards.MARKER.findall(issue.get("body") or "")
        for fp in wanted.intersection(markers):
            if fp in matches or len(markers) != 1:
                raise RuntimeError(f"Ambiguous issue fingerprint {fp!r} in {repo}")
            matches[fp] = issue
    return matches


def _audit_action(
    repo: str, card: audit_cards.AuditCard, issue: dict | None, retire_rejected: bool
) -> tuple[str, dict | None]:
    if card.verdict != "rejected":
        if issue is None:
            return "create", None
        if (
            issue["state"] == "open"
            and issue["body"].endswith(_AUDIT_PENDING)
            and issue["title"].startswith(card.title.split()[0] + " ")
        ):
            return "resume", None
        return "skip", None
    if not retire_rejected or not issue or not issue["title"].startswith("[EXPLORATION] "):
        return "skip", None
    if issue["state"] != "open" and issue.get("state_reason") != "not_planned":
        return "skip", None
    # If closing succeeded but a later field write failed, the disposition
    # comment records our unfinished retirement even on a now-closed issue.
    comments = _rest_list_paginated(f"repos/{repo}/issues/{issue['number']}/comments")
    suffix = f"{card.marker}\n{_AUDIT_PENDING}"
    pending = next((c for c in comments
                    if c["body"].startswith("Disposition: rejected\nClosure reason: NOT_PLANNED\n")
                    and c["body"].endswith(suffix)), None)
    return ("retire", pending) if issue["state"] == "open" or pending else ("skip", None)


def _apply_audit_action(
    repo: str,
    card: audit_cards.AuditCard,
    action: str,
    issue: dict | None,
    comment: dict | None,
    project_id: str,
    options: dict,
) -> int:
    base = f"repos/{repo}/issues"
    if action == "create":
        issue = _rest_post(
            base,
            {
                "title": card.title,
                "body": f"{card.body}\n{_AUDIT_PENDING}",
                "labels": list(card.labels),
            },
        )
    assert issue is not None
    path = f"{base}/{issue['number']}"
    current = _rest_get(path)
    if (
        "pull_request" in current
        or current["node_id"] != issue["node_id"]
        or audit_cards.MARKER.findall(current.get("body") or "") != [card.fingerprint]
    ):
        raise RuntimeError(f"Fingerprint or issue identity changed at {path}")
    if action == "retire":
        if not current["title"].startswith("[EXPLORATION] "):
            raise RuntimeError(f"Expected an exploration at {path}")
        if current["state"] != "open" and not (
            comment and current.get("state_reason") == "not_planned"
        ):
            raise RuntimeError(f"Unexpected closed issue at {path}")
        if comment is None:
            disposition = f"Disposition: rejected\nClosure reason: NOT_PLANNED\n\n{card.body}"
            comment = _rest_post(
                f"{path}/comments", {"body": f"{disposition}\n\n{card.marker}\n{_AUDIT_PENDING}"}
            )
        if current["state"] == "open":
            closed = _rest_patch(path, {"state": "closed", "state_reason": "not_planned"})
            if (closed["state"], closed.get("state_reason")) != ("closed", "not_planned"):
                raise RuntimeError(f"GitHub did not confirm NOT_PLANNED closure at {path}")
    elif (
        not current["body"].endswith(_AUDIT_PENDING)
        or current["state"] != "open"
        or not current["title"].startswith(card.title.split()[0] + " ")
    ):
        raise RuntimeError(f"Expected a pending audit issue at {path}")
    if action != "retire":
        labels = {label["name"] for label in current["labels"]}
        if labels != set(card.labels):
            raise RuntimeError(f"Expected labels {card.labels} at {path}, found {sorted(labels)}")
    _audit_sync(project_id, current["node_id"], options)
    if comment:
        _rest_patch(
            f"repos/{repo}/issues/comments/{comment['id']}",
            {"body": comment["body"].removesuffix("\n" + _AUDIT_PENDING)},
        )
    else:
        # Preserve edits made while the board was syncing.
        body = _rest_get(path)["body"]
        if audit_cards.MARKER.findall(body) != [card.fingerprint] or not body.endswith(
            _AUDIT_PENDING
        ):
            raise RuntimeError(f"Pending issue changed during board sync at {path}")
        _rest_patch(path, {"body": body.removesuffix("\n" + _AUDIT_PENDING)})
    return current["number"]


def audit_ingest(
    findings: Path, repo: str, objective: str, apply: bool, retire_rejected: bool, fmt: str
) -> None:
    cards = audit_cards.read_cards(findings, objective)
    for card in cards:
        if card.verdict == "confirmed":
            valid, errors = validate_card_body(card.body)
            if not valid:
                raise RuntimeError(f"Invalid defect {card.fingerprint}: {', '.join(errors)}")
    mappings = _resolve_project_mappings(get_sdlc_path())
    owner, sep, name = repo.partition("/")
    if (
        not sep
        or owner.casefold() != ORG.casefold()
        or owner.casefold() != str(mappings.get("organization")).casefold()
    ):
        raise RuntimeError("Expected owner/repo in the mapped GitHub organization")
    boards = get_projects_for_repo({"project_mappings": mappings}, name)
    if len(boards) != 1:
        raise RuntimeError(f"Expected one board for {repo}, found {len(boards)}")
    board = boards[0]
    project_id, fields = get_project_fields(board["number"])
    if not project_id:
        raise RuntimeError(f"Could not resolve board {board['number']}")
    by_name = {field["name"]: field for field in fields}
    if len(by_name) != len(fields):
        raise RuntimeError(f"Ambiguous field names on board {board['number']}")
    matches = _audit_matches(repo, cards) if cards else {}
    work = []
    report = []
    labels = set()
    for card in cards:
        issue = matches.get(card.fingerprint)
        action, comment = _audit_action(repo, card, issue, retire_rejected)
        entry = {"fingerprint": card.fingerprint, "action": action, "verdict": card.verdict}
        report.append(entry)
        if issue:
            entry["number"] = issue["number"]
        if action == "skip":
            continue
        entry.update(
            title=card.title or issue["title"],
            body=card.body,
            fields=card.fields,
            labels=card.labels,
        )
        options = {}
        for key, value in card.fields.items():
            if key not in by_name:
                raise RuntimeError(f"Missing field {key} on board {board['number']}")
            field = by_name[key]
            options[key] = (field, _resolve_field_option(board["name"], key, field, value))
        if action == "create":
            labels.update(card.labels)
        work.append((card, action, issue, comment, options, entry))
    missing_labels = []
    for label in sorted(labels):
        try:
            _rest_get(f"repos/{repo}/labels/{label}")
        except ApiNotFoundError as exc:
            if not apply:
                raise RuntimeError(
                    f"Missing label {label!r} in {repo}. Apply provisions canonical labels."
                ) from exc
            missing_labels.append(label)
    if missing_labels:
        catalog = {
            label["name"]: label for label in load_config().get("labels", {}).get("labels", [])
        }
        for label in missing_labels:
            if not catalog.get(label, {}).get("color"):
                raise RuntimeError(f"Missing canonical label definition for {label!r}")
        for label in missing_labels:
            _create_missing_label(
                name, label, catalog[label]["color"], catalog[label].get("description")
            )
    if apply:
        for start in range(0, len(work), _AUDIT_BATCH_SIZE):
            if start:
                time.sleep(1)
            for card, action, issue, comment, options, entry in work[
                start : start + _AUDIT_BATCH_SIZE
            ]:
                entry["number"] = _apply_audit_action(
                    repo, card, action, issue, comment, project_id, options
                )
    _out({"repo": repo, "board": board["number"], "dry_run": not apply, "actions": report}, fmt)


def main() -> None:
    project_choices = _active_project_choices()
    parser = argparse.ArgumentParser(
        description="Infiquetra SDLC Manager — Unified CLI for Infiquetra SDLC automation",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--format", choices=["text", "json", "markdown"], default="text", help="Output format"
    )

    subparsers = parser.add_subparsers(dest="resource", required=True)

    audit = subparsers.add_parser("audit-ingest", help="Route validated security audit findings")
    audit.add_argument("--findings", type=Path, required=True)
    audit.add_argument("--repo", required=True, help="Mapped owner/repository")
    audit.add_argument("--objective", required=True, help="Existing Objective option")
    mode = audit.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview actions (default)")
    mode.add_argument("--apply", action="store_true", help="Write issues and board fields")
    audit.add_argument("--retire-rejected", action="store_true", help="Retire matching explorations")

    # ===========================
    # BOARD
    # ===========================
    board_p = subparsers.add_parser("board", help="Project board operations")
    board_sp = board_p.add_subparsers(dest="action", required=True)

    board_view_p = board_sp.add_parser("view", help="View board items by column")
    board_view_p.add_argument("--project", required=True, choices=project_choices)
    board_view_p.add_argument("--status", help="Filter by status column (or operator state with --six-state)")
    board_view_p.add_argument(
        "--six-state",
        action="store_true",
        help="Read-only projection into Shaping/Ready/In Progress/In Review/Awaiting Validation/Done",
    )

    board_add_p = board_sp.add_parser("add", help="Add issue/PR to project(s)")
    board_add_p.add_argument(
        "--project",
        action="append",
        choices=project_choices,
        help=(
            "Target a specific project instead of repo-based default routing. "
            "Repeatable: pass --project more than once to place the item on "
            "multiple boards as independent memberships."
        ),
    )
    board_add_p.add_argument(
        "--repo",
        required=True,
        type=_normalize_repo_arg,
        help="Repository name (bare or infiquetra/<repo>)",
    )
    board_add_p.add_argument("--number", required=True, type=int, help="Issue or PR number")

    board_move_p = board_sp.add_parser("move", help="Move item to different column")
    board_move_p.add_argument(
        "--project",
        choices=project_choices,
        help=(
            "Name a board to VALIDATE against (it must already carry the "
            "issue) — Status is still written on EVERY board carrying the "
            "issue, all-or-none; this flag never restricts the write to one "
            "board"
        ),
    )
    board_move_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    board_move_p.add_argument("--number", required=True, type=int)
    board_move_p.add_argument(
        "--status",
        required=True,
        help="Target status (e.g. 'Implementing', 'Code review', 'Ready to close')",
    )

    board_archive_p = board_sp.add_parser("archive", help="Archive terminal workflow items")
    board_archive_p.add_argument("--project", required=True, choices=project_choices)
    board_archive_p.add_argument("--dry-run", action="store_true")

    board_wip_p = board_sp.add_parser("wip", help="Show WIP counts and limits")
    board_wip_p.add_argument("--project", required=True, choices=project_choices)

    board_standup_p = board_sp.add_parser(
        "standup", help="Standup prep — right-to-left board review"
    )
    board_standup_p.add_argument("--project", required=True, choices=project_choices)

    board_fields_p = board_sp.add_parser(
        "discover-fields", help="Discover all project fields and options"
    )
    board_fields_p.add_argument("--project", required=True, choices=project_choices)

    # ===========================
    # ISSUE
    # ===========================
    issue_p = subparsers.add_parser("issue", help="Issue creation and management")
    issue_sp = issue_p.add_subparsers(dest="action", required=True)

    issue_create_p = issue_sp.add_parser(
        "create",
        help="Interactive issue creation with optional parent linkage and metadata application",
    )
    issue_create_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    issue_create_p.add_argument(
        "--type",
        choices=_ISSUE_TYPES,
        help="Issue type (uses template). If omitted, decision-tree prompts for it.",
    )
    issue_create_p.add_argument(
        "--parent-ref",
        default=None,
        help="Optional pre-supplied 'repo#N' parent ref; skips the sub-issue prompt.",
    )
    issue_create_p.add_argument(
        "--skip-metadata",
        action="store_true",
        help="Skip post-create metadata (labels, project fields, sub-issue link, "
        "paired-card prompt). Useful for testing or scripted setup.",
    )
    issue_prepare_p = issue_sp.add_parser(
        "prepare",
        help="Prepare a team-aware issue draft and readiness sidecar without GitHub mutation",
    )
    issue_prepare_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    issue_prepare_p.add_argument(
        "--type",
        required=True,
        choices=_ISSUE_TYPES,
    )
    issue_prepare_p.add_argument("--team", required=True, choices=_TEAM_CHOICES)
    issue_prepare_p.add_argument("--project", required=True, choices=project_choices)
    issue_prepare_p.add_argument("--title", default=None)
    issue_prepare_p.add_argument("--status", default=None)
    issue_prepare_p.add_argument("--risk", default=None)
    issue_prepare_p.add_argument("--mode", default=None)
    issue_prepare_p.add_argument("--source-file", default=None)
    issue_prepare_p.add_argument(
        "--from",
        dest="from_ref",
        default=None,
        help="Source artifact ref: local path, GitHub issue/PR URL, branch ref, or search hint",
    )
    issue_prepare_p.add_argument(
        "--maturity",
        dest="handoff_maturity",
        default=None,
        help="Override inferred handoff maturity (classified by the Saga owner; "
        "accepts pending-confirmation and deferred-context)",
    )
    issue_prepare_p.add_argument(
        "--suggest",
        action="store_true",
        help="Record advisory issue-type, risk, status and objective suggestions in the "
        "sidecar. Applies nothing: --type/--risk/--status stay the decision, and a "
        "differing suggestion is logged as an override. Requires TYPESAFE_API_KEY.",
    )
    issue_prepare_p.add_argument(
        "--objective-option",
        dest="objective_options",
        action="append",
        default=[],
        help="An Objective candidate the --suggest judgment may choose among (repeatable). "
        "With none supplied the objective question is not asked.",
    )
    issue_prepare_p.add_argument(
        "--objective",
        default=None,
        help="The card's Objective: your decision, recorded in the sidecar and compared "
        "against the --suggest judgment. Must name a live Objective option on "
        "--project (validated live, so this flag needs gh auth); without it no "
        "Objective is recorded and no objective override is logged.",
    )
    issue_prepare_p.add_argument("source", nargs="*")

    issue_create_prepared_p = issue_sp.add_parser(
        "create-prepared",
        help="Create a prepared issue draft after readiness checks and final confirmation",
    )
    issue_create_prepared_p.add_argument("draft")
    issue_create_prepared_p.add_argument(
        "--yes",
        action="store_true",
        help="Apply the rendered mutation plan without an interactive prompt",
    )
    issue_create_prepared_p.add_argument(
        "--override-mapping",
        action="store_true",
        help="Create the issue before a missing project-mapping PR merges",
    )
    issue_create_prepared_p.add_argument(
        "--skip-approval",
        action="store_true",
        help="Bypass the Needs Operator Approval gate (operator's direct "
        "prepare->create path); otherwise approve via `issue approve` first",
    )

    issue_approve_p = issue_sp.add_parser(
        "approve",
        help="Batch-approve prepared drafts out of the Needs Operator Approval gate",
    )
    issue_approve_p.add_argument(
        "drafts",
        nargs="+",
        help="One or more prepared draft markdown paths to approve",
    )

    issue_invalidate_p = issue_sp.add_parser(
        "invalidate-bogus-objectives",
        help="Retire pre-#111 prepare verdicts that logged a source path as the "
        "Objective. Appends invalidation records; the log is never rewritten. "
        "Idempotent: reruns append nothing.",
    )
    issue_invalidate_p.add_argument(
        "--log-dir",
        default=None,
        help="Verdict log directory (default: INFIQUETRA_TYPESAFE_LOG_DIR or "
        "~/.claude/typesafe)",
    )
    issue_invalidate_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be retired without appending anything",
    )

    # #380: capture-side producer of the ship-policy intent envelope. Answer values are
    # validated against the fleet interview's closed vocabulary at render time (fail
    # closed), never enumerated here a second time.
    issue_intent_envelope_p = issue_sp.add_parser(
        "intent-envelope",
        help="Render the schema-validated intent-envelope block to embed in an issue body",
    )
    issue_intent_envelope_p.add_argument(
        "--run-mode",
        required=True,
        help="The run_mode answer (typed against the fleet interview's closed options)",
    )
    issue_intent_envelope_p.add_argument(
        "--reviews-required", default=None, help="Ceremony gate: gate|auto (default gate)"
    )
    issue_intent_envelope_p.add_argument(
        "--merge", default=None, help="Ceremony gate: gate|auto (default gate)"
    )
    issue_intent_envelope_p.add_argument(
        "--deploy-nonprod", default=None, help="Ceremony gate: gate|auto (default gate)"
    )
    issue_intent_envelope_p.add_argument("--authored-by", default="")

    # U3 (#279): issue write verbs — close / reopen / comment / label-add / label-remove
    audit_check_p = issue_sp.add_parser(
        "audit-check", help="Say whether each issue has a valid audit (no AI)"
    )
    audit_check_p.add_argument(
        "--goal-readiness",
        action="store_true",
        help="Report whole-goal readiness summary (fresh, missing, stale, blocking) across all selected issues",
    )
    audit_run_p = issue_sp.add_parser(
        "audit-run", help="Audit issues as one set and record the result on each (uses AI)"
    )
    for audit_p in (audit_check_p, audit_run_p):
        audit_p.add_argument(
            "--issue",
            dest="issues",
            action="extend",
            nargs="+",
            required=True,
            # audit-check reports a bad name as that issue's state and checks the rest.
            type=str if audit_p is audit_check_p else _issue_ref_arg,
            metavar="REPO#N",
            help="One or more issues, as repo#number or infiquetra/repo#number; can be repeated",
        )
    audit_run_p.add_argument(
        "--reviewer",
        default="codex",
        help="codex (default) or claude (contained CLI runners; any agent may author a valid audit record)",
    )
    audit_run_p.add_argument(
        "--max-budget-usd", type=float, default=None, help="Spending limit, required for claude"
    )
    audit_run_p.add_argument(
        "--dry-run", action="store_true", help="Run the audit and print the records, post nothing"
    )
    audit_list_p = issue_sp.add_parser(
        "audit-list", help="List open issues without a valid audit (no AI)"
    )
    audit_list_p.add_argument(
        "--since",
        type=_date_arg,
        default=None,
        help="Only cards whose Status was last set on or after this date (YYYY-MM-DD)",
    )
    audit_list_p.add_argument(
        "--status",
        default="Ready for Planning",
        help="Board Status to scan (default: 'Ready for Planning')",
    )
    audit_list_p.add_argument(
        "--all-statuses",
        action="store_true",
        help="Scan open issues across every board Status regardless of current status",
    )

    issue_close_p = issue_sp.add_parser("close", help="Close a GitHub issue (idempotent)")
    issue_close_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    issue_close_p.add_argument("--number", required=True, type=int)

    issue_reopen_p = issue_sp.add_parser("reopen", help="Reopen a closed GitHub issue (idempotent)")
    issue_reopen_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    issue_reopen_p.add_argument("--number", required=True, type=int)

    issue_comment_p = issue_sp.add_parser("comment", help="Post a comment on a GitHub issue")
    issue_comment_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    issue_comment_p.add_argument("--number", required=True, type=int)
    issue_comment_p.add_argument("--body", required=True)

    issue_label_add_p = issue_sp.add_parser(
        "label-add", help="Add a label to a GitHub issue (idempotent)"
    )
    issue_label_add_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    issue_label_add_p.add_argument("--number", required=True, type=int)
    issue_label_add_p.add_argument("--label", required=True)

    issue_label_remove_p = issue_sp.add_parser(
        "label-remove", help="Remove a label from a GitHub issue (idempotent — 404 = success)"
    )
    issue_label_remove_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    issue_label_remove_p.add_argument("--number", required=True, type=int)
    issue_label_remove_p.add_argument("--label", required=True)

    # ===========================
    # LABELS
    # ===========================
    labels_p = subparsers.add_parser("labels", help="Label management")
    labels_sp = labels_p.add_subparsers(dest="action", required=True)

    labels_sync_p = labels_sp.add_parser(
        "sync-fields", help="Sync initiative/objective labels to project fields"
    )
    labels_sync_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    labels_sync_p.add_argument("--number", required=True, type=int)

    labels_audit_p = labels_sp.add_parser("audit", help="Check repo has all SDLC labels")
    labels_audit_p.add_argument("--repo", required=True, type=_normalize_repo_arg)

    labels_deploy_p = labels_sp.add_parser("deploy", help="Create/update all labels in repo")
    labels_deploy_p.add_argument("--repo", required=True, type=_normalize_repo_arg)

    labels_auto_p = labels_sp.add_parser("auto-label", help="Apply auto-label rules to issue")
    labels_auto_p.add_argument(
        "--suggest",
        action="store_true",
        help="Print the widen-only union of rule-matched and model-suggested labels and "
        "apply NOTHING. The regular-expression rules stay the floor; the model may only "
        "add. Requires TYPESAFE_API_KEY.",
    )
    labels_auto_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    labels_auto_p.add_argument("--number", required=True, type=int)

    # ===========================
    # FIELDS
    # ===========================
    fields_p = subparsers.add_parser("fields", help="Project field management")
    fields_sp = fields_p.add_subparsers(dest="action", required=True)

    fields_create_p = fields_sp.add_parser(
        "create-option",
        help=(
            "Inspect a single-select field and its existing options ahead of adding "
            "one — performs NO mutation (a one-option write is not safe; the option "
            "set is overwritten whole)"
        ),
    )
    fields_create_p.add_argument("--project", required=True, choices=project_choices)
    fields_create_p.add_argument(
        "--field", required=True, help="Field name (e.g. initiative, objective)"
    )
    fields_create_p.add_argument(
        "--option",
        required=True,
        help="Name of the option to inspect the field against (NO mutation is "
        "performed; adding an option safely goes through 'fields set-options')",
    )

    fields_setopts_p = fields_sp.add_parser(
        "set-options",
        help=(
            "Replace a single-select field's option set via the identity-preserving "
            "helper (complete desired list required; existing ids preserved)"
        ),
    )
    fields_setopts_p.add_argument("--project", required=True, choices=project_choices)
    fields_setopts_p.add_argument(
        "--field", required=True, help="Field name (e.g. Status, Objective)"
    )
    fields_setopts_p.add_argument(
        "--options-file",
        required=True,
        help="JSON file holding the COMPLETE desired option list "
        "[{name, color, description?, id?}] — retained/renamed options carry their existing id",
    )
    fields_setopts_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the option list against the live field and stop without writing",
    )

    fields_discover_p = fields_sp.add_parser("discover", help="Discover all fields and options")
    fields_discover_p.add_argument("--project", required=True, choices=project_choices)

    # ===========================
    # METRICS
    # ===========================
    metrics_p = subparsers.add_parser("metrics", help="Flow metrics and analysis")
    metrics_sp = metrics_p.add_subparsers(dest="action", required=True)

    metrics_ct_p = metrics_sp.add_parser("cycle-time", help="Cycle time percentiles")
    metrics_ct_p.add_argument("--project", required=True, choices=project_choices)
    metrics_ct_p.add_argument("--days", type=int, default=30)
    metrics_ct_p.add_argument(
        "--type", choices=["capability", "enhancement", "defect", "exploration"]
    )

    metrics_th_p = metrics_sp.add_parser("throughput", help="Items deployed per week")
    metrics_th_p.add_argument("--project", required=True, choices=project_choices)
    metrics_th_p.add_argument("--weeks", type=int, default=4)

    metrics_age_p = metrics_sp.add_parser("wip-age", help="Age of in-progress items")
    metrics_age_p.add_argument("--project", required=True, choices=project_choices)

    metrics_col_p = metrics_sp.add_parser(
        "column-time", help="Time in each column for a specific item"
    )
    metrics_col_p.add_argument("--project", required=True, choices=project_choices)
    metrics_col_p.add_argument("--number", required=True, type=int)

    # ===========================
    # MILESTONES
    # ===========================
    ms_p = subparsers.add_parser("milestones", help="Milestone management for Objectives")
    ms_sp = ms_p.add_subparsers(dest="action", required=True)

    ms_create_p = ms_sp.add_parser("create", help="Create milestone for Objective")
    ms_create_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    ms_create_p.add_argument(
        "--title", required=True, help="Milestone title (e.g. 'Pilot: Auth MVP')"
    )
    ms_create_p.add_argument("--due-date", required=True, help="Due date (YYYY-MM-DD)")
    ms_create_p.add_argument("--description", default="", help="Milestone description")

    ms_list_p = ms_sp.add_parser("list", help="List milestones")
    ms_list_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    ms_list_p.add_argument("--state", choices=["open", "closed", "all"], default="open")

    ms_progress_p = ms_sp.add_parser("progress", help="Show milestone completion percent")
    ms_progress_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    ms_progress_p.add_argument("--milestone", required=True, type=int, help="Milestone number")

    ms_link_p = ms_sp.add_parser("link", help="Link issue to milestone")
    ms_link_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    ms_link_p.add_argument("--issue", required=True, type=int)
    ms_link_p.add_argument("--milestone", required=True, type=int)

    # ===========================
    # ROLLOUT
    # ===========================
    rollout_p = subparsers.add_parser("rollout", help="Rollout tracking and deployment")
    rollout_sp = rollout_p.add_subparsers(dest="action", required=True)

    rollout_status_p = rollout_sp.add_parser("status", help="Show rollout status")
    rollout_status_p.add_argument("--team", help="Filter by team")

    rollout_gap_p = rollout_sp.add_parser("gap-analysis", help="Check what's missing from a repo")
    rollout_gap_p.add_argument("--repo", required=True, type=_normalize_repo_arg)

    rollout_labels_p = rollout_sp.add_parser("deploy-labels", help="Deploy all SDLC labels to repo")
    rollout_labels_p.add_argument("--repo", required=True, type=_normalize_repo_arg)

    rollout_templates_p = rollout_sp.add_parser(
        "deploy-templates", help="Deploy all SDLC templates to repo"
    )
    rollout_templates_p.add_argument("--repo", required=True, type=_normalize_repo_arg)

    rollout_all_p = rollout_sp.add_parser("deploy-all", help="Full SDLC deployment to repo")
    rollout_all_p.add_argument("--repo", required=True, type=_normalize_repo_arg)

    # ===========================
    # FLOW (Phase C — operator-facing GraphQL/REST surface)
    # ===========================
    flow_p = subparsers.add_parser("flow", help="Operator-facing GraphQL + REST helpers")
    flow_sp = flow_p.add_subparsers(dest="action", required=True)

    flow_setfield_p = flow_sp.add_parser(
        "set-field",
        help="Set a single-select project field on a card",
    )
    flow_setfield_p.add_argument("--project", required=True, help="Project name (e.g., operations)")
    flow_setfield_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    flow_setfield_numbers = flow_setfield_p.add_mutually_exclusive_group(required=True)
    flow_setfield_numbers.add_argument("--number", type=int)
    flow_setfield_numbers.add_argument("--numbers", type=_parse_numbers_arg)
    flow_setfield_p.add_argument(
        "--field",
        required=True,
        action="append",
        help="Field name (repeat with --option to set multiple fields)",
    )
    flow_setfield_p.add_argument(
        "--option",
        required=True,
        action="append",
        help="Option name, case-insensitive (repeat with --field)",
    )
    flow_setfield_p.add_argument(
        "--correction",
        action="store_true",
        help=(
            "Restrict this write to Status/Stage correction fields (saga submission "
            "seam). Operator writes of Initiative/Objective omit this flag."
        ),
    )
    flow_setfield_p.add_argument(
        "--reason",
        default=None,
        help=(
            "Why this lifecycle move is happening, recorded verbatim in the "
            "write evidence for every board. Optional: when omitted the "
            "evidence records 'reason-not-supplied' rather than a fabricated "
            "justification."
        ),
    )

    flow_options_p = flow_sp.add_parser(
        "field-options",
        help="List current options for a project field (live discovery)",
    )
    flow_options_p.add_argument("--project", required=True)
    flow_options_p.add_argument("--field", required=True)

    flow_disc_p = flow_sp.add_parser(
        "discover-project",
        help="Resolve which project(s) a repo is mapped to",
    )
    flow_disc_p.add_argument("--repo", required=True, type=_normalize_repo_arg)

    flow_assign_mimir_p = flow_sp.add_parser(
        "assign-mimir",
        help="Apply the covered repository's Team Mimir intake trigger (idempotent)",
    )
    flow_assign_mimir_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    flow_assign_mimir_p.add_argument("--number", required=True, type=int)

    flow_link_p = flow_sp.add_parser(
        "link-sub-issue",
        help="Link child as native sub-issue of parent (cross-repo supported, idempotent)",
    )
    flow_link_p.add_argument("--parent-repo", required=True, type=_normalize_repo_arg)
    flow_link_p.add_argument("--parent-number", required=True, type=int)
    flow_link_p.add_argument("--child-repo", required=True, type=_normalize_repo_arg)
    flow_link_p.add_argument("--child-number", required=True, type=int)

    flow_unlink_p = flow_sp.add_parser(
        "unlink-sub-issue",
        help="Remove a native parent/child relationship (cross-repo supported, idempotent)",
    )
    flow_unlink_p.add_argument("--parent-repo", required=True, type=_normalize_repo_arg)
    flow_unlink_p.add_argument("--parent-number", required=True, type=int)
    flow_unlink_p.add_argument("--child-repo", required=True, type=_normalize_repo_arg)
    flow_unlink_p.add_argument("--child-number", required=True, type=int)

    flow_label_p = flow_sp.add_parser(
        "verify-label",
        help="Self-healing label create (404 → create; exists → no-op; other errors raise)",
    )
    flow_label_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    flow_label_p.add_argument("--name", required=True)
    flow_label_p.add_argument("--color", default=None, help="Hex color without leading '#'")
    flow_label_p.add_argument("--description", default=None)

    flow_validate_p = flow_sp.add_parser(
        "validate-card",
        help="Run card_validator schema check on an existing issue body",
    )
    flow_validate_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    flow_validate_p.add_argument("--number", required=True, type=int)

    flow_intake_p = flow_sp.add_parser(
        "compile-qa-intake",
        help="Print a card's QA Directive as a team-hermod intake (read-only)",
    )
    flow_intake_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    flow_intake_p.add_argument("--number", required=True, type=int)
    flow_intake_p.add_argument(
        "--build", required=True, help="Commit, version or nonprod URL of the build to test"
    )
    flow_intake_p.add_argument("--requester", default="mission-control")
    # dest != "format": a subcommand default would overwrite the global --format.
    flow_intake_p.add_argument(
        "--format",
        dest="intake_format",
        choices=("markdown", "json"),
        help="Intake brief or job payload (default: markdown, or json with the global --format json)",
    )

    flow_repair_p = flow_sp.add_parser(
        "repair-window",
        help=(
            "Open/close a repair window (schema-declared repair-window label + "
            "test-result citation; idempotent; never a project-field write)"
        ),
    )
    flow_repair_p.add_argument("--repo", required=True, type=_normalize_repo_arg)
    flow_repair_p.add_argument("--number", required=True, type=int)
    # dest != "action": the flow subparsers already claim dest="action" for the
    # subcommand name — a bare --action would overwrite it and the dispatch
    # would never see "repair-window".
    flow_repair_p.add_argument(
        "--action",
        dest="repair_action",
        required=True,
        choices=("open", "close"),
    )
    flow_repair_p.add_argument(
        "--citation",
        required=True,
        help=(
            "Verbatim test result justifying this transition: the FAILING "
            "result on open, the PASSING result on close"
        ),
    )

    # ===========================
    # CONFIG
    # ===========================
    config_p = subparsers.add_parser("config", help="Configuration operations")
    config_sp = config_p.add_subparsers(dest="action", required=True)
    config_sp.add_parser("show", help="Show loaded configuration")
    config_sp.add_parser(
        "show-defaults", help="Show per-user defaults from ~/.claude/sdlc-defaults.json"
    )
    config_init_p = config_sp.add_parser(
        "init-defaults",
        help="First-run wizard to seed per-user defaults",
    )
    config_init_p.add_argument(
        "--non-interactive",
        action="store_true",
        help="Seed with auto-detected values only (gh login as assignee, etc.); no prompts",
    )

    # ===========================
    # PARSE AND ROUTE
    # ===========================
    args = parser.parse_args()
    fmt = args.format

    try:
        if args.resource == "audit-ingest":
            audit_ingest(args.findings, args.repo, args.objective, args.apply, args.retire_rejected, fmt)
        elif args.resource == "board":
            if args.action == "view":
                if getattr(args, "six_state", False):
                    board_view_six_state(args.project, args.status, fmt)
                else:
                    board_view(args.project, args.status, fmt)
            elif args.action == "add":
                # `--project` is repeatable (action="append"): args.project is
                # None (repo-mapping default) or a list of named projects.
                board_add(args.repo, args.number, fmt, project_names=args.project)
            elif args.action == "move":
                if not board_move(
                    args.repo,
                    args.number,
                    args.status,
                    fmt,
                    project_name=args.project,
                ):
                    raise SystemExit(1)
            elif args.action == "archive":
                board_archive(args.project, args.dry_run, fmt)
            elif args.action == "wip":
                board_wip(args.project, fmt)
            elif args.action == "standup":
                board_standup(args.project, fmt)
            elif args.action == "discover-fields":
                board_discover_fields(args.project, fmt)

        elif args.resource == "issue":
            if args.action == "create":
                issue_create(
                    args.repo,
                    args.type,
                    fmt,
                    parent_ref=args.parent_ref,
                    skip_metadata=args.skip_metadata,
                )
            elif args.action == "prepare":
                source, source_artifact = _resolve_prepare_source(
                    args.source,
                    args.source_file,
                    args.from_ref,
                )
                objective = (
                    _validate_prepare_objective(args.project, args.objective)
                    if args.objective
                    else None
                )
                issue_prepare(
                    repo=args.repo,
                    issue_type=args.type,
                    team=args.team,
                    project=args.project,
                    source=source,
                    title=args.title,
                    status=args.status,
                    risk=args.risk,
                    mode=args.mode,
                    handoff_maturity=args.handoff_maturity,
                    source_artifact=source_artifact,
                    fmt=fmt,
                    objective=objective,
                    suggest=args.suggest,
                    objective_options=args.objective_options,
                )
            elif args.action == "create-prepared":
                issue_create_prepared(
                    Path(args.draft),
                    fmt=fmt,
                    auto_confirm=args.yes,
                    override_mapping=args.override_mapping,
                    skip_approval=args.skip_approval,
                )
            elif args.action == "approve":
                prepared_approve_batch([Path(d) for d in args.drafts], fmt=fmt)
            elif args.action == "invalidate-bogus-objectives":
                issue_invalidate_bogus_objectives(
                    fmt,
                    log_dir=Path(args.log_dir) if args.log_dir else None,
                    dry_run=args.dry_run,
                )
            elif args.action == "intent-envelope":
                issue_render_intent_envelope(
                    args.run_mode,
                    reviews_required=args.reviews_required,
                    merge=args.merge,
                    deploy_nonprod=args.deploy_nonprod,
                    authored_by=args.authored_by,
                )
            # U3 (#279): issue write verbs
            elif args.action in ("audit-check", "audit-run", "audit-list"):
                # Imported here because issue_audit imports this module.
                import issue_audit

                if args.action == "audit-check":
                    if args.goal_readiness:
                        sys.exit(issue_audit.ready_command(args.issues, fmt))
                    sys.exit(issue_audit.check_command(args.issues, fmt))
                if args.action == "audit-list":
                    list_status = None if args.all_statuses else args.status
                    sys.exit(issue_audit.list_command(args.since, fmt, list_status))
                sys.exit(
                    issue_audit.run_command(
                        args.issues, args.reviewer, args.dry_run, args.max_budget_usd, fmt
                    )
                )
            elif args.action == "close":
                issue_close(args.repo, args.number, fmt)
            elif args.action == "reopen":
                issue_reopen(args.repo, args.number, fmt)
            elif args.action == "comment":
                issue_comment(args.repo, args.number, args.body, fmt)
            elif args.action == "label-add":
                issue_label_add(args.repo, args.number, args.label, fmt)
            elif args.action == "label-remove":
                issue_label_remove(args.repo, args.number, args.label, fmt)

        elif args.resource == "labels":
            if args.action == "sync-fields":
                labels_sync_fields(args.repo, args.number, fmt)
            elif args.action == "audit":
                labels_audit(args.repo, fmt)
            elif args.action == "deploy":
                labels_deploy(args.repo, fmt)
            elif args.action == "auto-label":
                labels_auto_label(args.repo, args.number, fmt, suggest=args.suggest)

        elif args.resource == "fields":
            if args.action == "create-option":
                fields_create_option(args.project, args.field, args.option, fmt)
            elif args.action == "set-options":
                fields_set_options(args.project, args.field, args.options_file, args.dry_run)
            elif args.action == "discover":
                fields_discover(args.project, fmt)

        elif args.resource == "metrics":
            if args.action == "cycle-time":
                metrics_cycle_time(args.project, args.days, args.type, fmt)
            elif args.action == "throughput":
                metrics_throughput(args.project, args.weeks, fmt)
            elif args.action == "wip-age":
                metrics_wip_age(args.project, fmt)
            elif args.action == "column-time":
                metrics_column_time(args.project, args.number, fmt)

        elif args.resource == "milestones":
            if args.action == "create":
                milestones_create(args.repo, args.title, args.due_date, args.description, fmt)
            elif args.action == "list":
                milestones_list(args.repo, args.state, fmt)
            elif args.action == "progress":
                milestones_progress(args.repo, args.milestone, fmt)
            elif args.action == "link":
                milestones_link(args.repo, args.issue, args.milestone, fmt)

        elif args.resource == "rollout":
            if args.action == "status":
                rollout_status(args.team, fmt)
            elif args.action == "gap-analysis":
                rollout_gap_analysis(args.repo, fmt)
            elif args.action == "deploy-labels":
                rollout_deploy_labels(args.repo, fmt)
            elif args.action == "deploy-templates":
                rollout_deploy_templates(args.repo, fmt)
            elif args.action == "deploy-all":
                rollout_deploy_all(args.repo, fmt)

        elif args.resource == "flow":
            if args.action == "set-field":
                if len(args.field) != len(args.option):
                    raise RuntimeError(
                        "flow set-field requires the same number of --field and --option values"
                    )
                if args.numbers is not None or len(args.field) > 1:
                    flow_set_fields_bulk(
                        args.project,
                        args.repo,
                        args.numbers if args.numbers is not None else [args.number],
                        list(zip(args.field, args.option, strict=True)),
                        fmt,
                        correction=bool(getattr(args, "correction", False)),
                        reason=getattr(args, "reason", None),
                    )
                else:
                    flow_set_field(
                        args.project,
                        args.repo,
                        args.number,
                        args.field[0],
                        args.option[0],
                        fmt,
                        correction=bool(getattr(args, "correction", False)),
                        reason=getattr(args, "reason", None),
                    )
            elif args.action == "field-options":
                flow_field_options(args.project, args.field, fmt)
            elif args.action == "discover-project":
                flow_discover_project(args.repo, fmt)
            elif args.action == "assign-mimir":
                flow_assign_mimir(args.repo, args.number, fmt)
            elif args.action == "link-sub-issue":
                flow_link_sub_issue(
                    args.parent_repo, args.parent_number, args.child_repo, args.child_number, fmt
                )
            elif args.action == "unlink-sub-issue":
                flow_unlink_sub_issue(
                    args.parent_repo, args.parent_number, args.child_repo, args.child_number, fmt
                )
            elif args.action == "verify-label":
                flow_verify_label(args.repo, args.name, args.color, args.description, fmt)
            elif args.action == "validate-card":
                flow_validate_card(args.repo, args.number, fmt)
            elif args.action == "compile-qa-intake":
                flow_compile_qa_intake(
                    args.repo,
                    args.number,
                    args.build,
                    args.requester,
                    args.intake_format or ("json" if fmt == "json" else "markdown"),
                )
            elif args.action == "repair-window":
                flow_repair_window(args.repo, args.number, args.repair_action, args.citation, fmt)

        elif args.resource == "config":
            if args.action == "show":
                config_show(fmt)
            elif args.action == "show-defaults":
                config_show_defaults(fmt)
            elif args.action == "init-defaults":
                config_init_defaults(args.non_interactive, fmt)

    except KeyboardInterrupt:
        print("\nAborted.", file=sys.stderr)
        sys.exit(1)
    except LifecycleMutationHaltError as e:
        # W6: a compensation halts with its own arm — non-zero exit, named
        # divergence, no traceback, and never swallowed by the RuntimeError
        # arm into an ordinary-looking command failure.
        _error(str(e))
        sys.exit(1)
    except RuntimeError as e:
        _error(str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
