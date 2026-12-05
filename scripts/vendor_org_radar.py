#!/usr/bin/env python3
"""Report upstream skills that allowlisted vendor organizations have newly published.

For every repository in ``schemas/allowlisted-vendor-orgs.json`` this reads one
recursive listing from the GitHub Git Trees API, keeps the paths of files named
``SKILL.md``, and reports the ones ``schemas/vendor-radar-baseline.json`` does
not already record. It writes a Markdown report and a small JSON summary.

What it deliberately does not do:

* It never downloads, parses, imports or runs a skill. Only path strings from
  the tree listing are read; no blob, contents or raw endpoint is requested.
* It never writes anywhere but the two output files, and makes only GET
  requests against ``api.github.com``.
* It never prints a credential. ``GITHUB_TOKEN`` is sent as a request header
  when set, and every string that reaches an output is redacted first.

Standard library only. ``--fixtures`` replaces the network with a directory of
saved tree payloads named ``<owner>__<repo>.json``, which is how the tests and
an offline maintainer run it.

Exit status: 0 when every watched repository was read (whether or not anything
new was found), 1 when a repository could not be read or its listing was
truncated, 2 when the allowlist, baseline or arguments are unusable.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ALLOWLIST = Path("schemas") / "allowlisted-vendor-orgs.json"
DEFAULT_BASELINE = Path("schemas") / "vendor-radar-baseline.json"
SCHEMA_VERSION = "1"

API_ROOT = "https://api.github.com"
API_VERSION = "2022-11-28"
USER_AGENT = "vendor-org-radar"
REQUEST_TIMEOUT_SECONDS = 30
# GitHub caps a recursive tree response at 7 MB; anything far past that is not one.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
SKILL_DOCUMENT_NAME = "SKILL.md"
MAX_REPORTED_PATH_LENGTH = 300
REDACTED = "[REDACTED]"

ORGANIZATION = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
REPOSITORY_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")

# Shapes of well-known credentials, plus the two places a credential rides in a
# URL. An upstream path or an error message is untrusted text, so each is
# passed through these before it can reach a report, a summary or a log.
CREDENTIAL_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?i)\b(?:bearer|token|basic)\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"(?i)(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),
    re.compile(
        r"(?i)(?<=[?&;])(?:access_token|token|api_key|apikey|key|secret|password|signature)"
        r"=[^&\s]+"
    ),
)
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")


class RadarError(Exception):
    """The allowlist, the baseline or an argument cannot be used."""


class FetchError(Exception):
    """One repository's tree listing could not be obtained."""


def redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Remove credential-shaped substrings, and any exact known secret, from ``text``."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    for pattern in CREDENTIAL_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def display_text(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Untrusted text made safe to place inside a Markdown code span or a log line."""
    cleaned = CONTROL_CHARACTERS.sub("?", redact(text, secrets)).replace("`", "'")
    if len(cleaned) > MAX_REPORTED_PATH_LENGTH:
        cleaned = cleaned[:MAX_REPORTED_PATH_LENGTH] + "..."
    return cleaned


def _read_json_object(path: Path, label: str) -> dict[str, object]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise RadarError(f"{label} {path} could not be read: {error}") from error
    except json.JSONDecodeError as error:
        raise RadarError(f"{label} {path} is not valid JSON: {error}") from error
    if not isinstance(document, dict):
        raise RadarError(f"{label} {path} must be a JSON object")
    if document.get("schema_version") != SCHEMA_VERSION:
        raise RadarError(f'{label} {path} must declare schema_version "{SCHEMA_VERSION}"')
    return document


def load_allowlist(path: Path) -> list[tuple[str, str]]:
    """The watched ``(owner/name, branch)`` pairs, in allowlist order.

    Every name is checked against a strict pattern before it can become part of
    a request URL, and a repository must belong to the organization it is
    listed under, so the radar cannot be pointed outside the allowlist.
    """
    document = _read_json_object(path, "allowlist")
    organizations = document.get("organizations")
    if not isinstance(organizations, list) or not organizations:
        raise RadarError(f"allowlist {path} must list at least one organization")
    watched: list[tuple[str, str]] = []
    seen_organizations: set[str] = set()
    seen_repositories: set[str] = set()
    for entry in organizations:
        if not isinstance(entry, dict):
            raise RadarError(f"allowlist {path}: every organization entry must be an object")
        organization = entry.get("organization")
        if not isinstance(organization, str) or not ORGANIZATION.fullmatch(organization):
            raise RadarError(f"allowlist {path}: {organization!r} is not an organization name")
        if organization.casefold() in seen_organizations:
            raise RadarError(f"allowlist {path}: organization {organization} is listed twice")
        seen_organizations.add(organization.casefold())
        repositories = entry.get("repositories")
        if not isinstance(repositories, list) or not repositories:
            raise RadarError(f"allowlist {path}: {organization} must watch at least one repository")
        for watch in repositories:
            if not isinstance(watch, dict):
                raise RadarError(f"allowlist {path}: {organization} has a malformed repository")
            repository, branch = watch.get("repository"), watch.get("branch")
            if not isinstance(repository, str) or repository.count("/") != 1:
                raise RadarError(f"allowlist {path}: {repository!r} is not an owner/name slug")
            owner, name = repository.split("/")
            if owner.casefold() != organization.casefold():
                raise RadarError(
                    f"allowlist {path}: {repository} is not owned by its organization "
                    f"{organization}"
                )
            if not REPOSITORY_NAME.fullmatch(name) or name in (".", ".."):
                raise RadarError(f"allowlist {path}: {repository!r} is not an owner/name slug")
            if (
                not isinstance(branch, str)
                or not BRANCH.fullmatch(branch)
                or ".." in branch
                or "//" in branch
            ):
                raise RadarError(f"allowlist {path}: {repository} has an unusable branch")
            if repository.casefold() in seen_repositories:
                raise RadarError(f"allowlist {path}: repository {repository} is listed twice")
            seen_repositories.add(repository.casefold())
            watched.append((repository, branch))
    return watched


def load_baseline(path: Path) -> dict[str, set[str]]:
    """Known skill paths per repository, keyed by the casefolded ``owner/name``."""
    document = _read_json_object(path, "baseline")
    repositories = document.get("repositories")
    if not isinstance(repositories, dict):
        raise RadarError(f"baseline {path}: repositories must be an object")
    known: dict[str, set[str]] = {}
    for repository, paths in repositories.items():
        if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
            raise RadarError(f"baseline {path}: {repository} must map to a list of paths")
        known.setdefault(repository.casefold(), set()).update(paths)
    return known


class _SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only when it stays on the GitHub API host.

    GitHub answers a renamed repository with a redirect. The standard handler
    would resend the Authorization header to wherever a redirect points, so any
    target other than ``https://api.github.com/`` is refused instead.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(API_ROOT + "/"):
            raise urllib.error.HTTPError(
                req.full_url, code, "redirect leaves the GitHub API host", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener(request: urllib.request.Request, timeout: float):
    return urllib.request.build_opener(_SameHostRedirects).open(request, timeout=timeout)


def tree_url(repository: str, branch: str) -> str:
    owner, name = repository.split("/")
    return (
        f"{API_ROOT}/repos/{urllib.parse.quote(owner, safe='')}/"
        f"{urllib.parse.quote(name, safe='')}/git/trees/"
        f"{urllib.parse.quote(branch, safe='')}?recursive=1"
    )


def fetch_tree(
    repository: str,
    branch: str,
    *,
    token: str | None,
    opener: Callable[..., object] | None = None,
) -> object:
    """One read-only Git Trees request. The payload is returned as parsed JSON, never run."""
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(tree_url(repository, branch), headers=headers, method="GET")
    try:
        with (opener or _default_opener)(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            payload = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise FetchError(f"GitHub answered HTTP {error.code} ({error.reason})") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise FetchError(f"request failed: {getattr(error, 'reason', error)}") from error
    if len(payload) > MAX_RESPONSE_BYTES:
        raise FetchError("response is larger than a tree listing can be")
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise FetchError(f"response is not JSON: {error}") from error


def load_fixture_tree(fixtures: Path, repository: str) -> object:
    """The saved tree payload for ``repository``: ``<owner>__<repo>.json`` under ``fixtures``."""
    owner, name = repository.split("/")
    path = fixtures / f"{owner}__{name}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise FetchError(f"no fixture named {path.name}") from error
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise FetchError(f"fixture {path.name} could not be read as JSON: {error}") from error


def skill_paths(payload: object) -> tuple[list[str], bool]:
    """Paths of the ``SKILL.md`` blobs in a tree payload, and whether GitHub truncated it.

    Only the ``path`` and ``type`` of each entry are looked at. Every other
    field, and anything that is not the expected shape, is ignored.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("tree"), list):
        raise FetchError("payload is not a Git Trees listing")
    found: set[str] = set()
    for entry in payload["tree"]:
        if not isinstance(entry, dict) or entry.get("type") != "blob":
            continue
        path = entry.get("path")
        if isinstance(path, str) and path.rsplit("/", 1)[-1] == SKILL_DOCUMENT_NAME:
            found.add(path)
    return sorted(found), payload.get("truncated") is True


def discover(
    watched: list[tuple[str, str]],
    baseline: dict[str, set[str]],
    *,
    fixtures: Path | None,
    token: str | None,
    opener: Callable[..., object] | None = None,
) -> list[dict[str, object]]:
    """One result per watched repository: its new paths, or why it could not be read."""
    secrets = (token,) if token else ()
    results: list[dict[str, object]] = []
    for repository, branch in watched:
        result: dict[str, object] = {
            "repository": repository,
            "branch": branch,
            "new": [],
            "known": 0,
            "truncated": False,
            "error": None,
        }
        try:
            if fixtures is not None:
                payload = load_fixture_tree(fixtures, repository)
            else:
                payload = fetch_tree(repository, branch, token=token, opener=opener)
            paths, truncated = skill_paths(payload)
        except FetchError as error:
            result["error"] = display_text(str(error), secrets)
        else:
            known = baseline.get(repository.casefold(), set())
            result["new"] = [path for path in paths if path not in known]
            result["known"] = len(paths) - len(result["new"])
            result["truncated"] = truncated
        results.append(result)
    return results


def summarize(results: list[dict[str, object]]) -> dict[str, object]:
    new_count = sum(len(result["new"]) for result in results)
    return {
        "has_new": new_count > 0,
        "new_count": new_count,
        "repos_checked": sum(1 for result in results if result["error"] is None),
        "repos_failed": sum(1 for result in results if result["error"] is not None),
        "repos_truncated": sum(1 for result in results if result["truncated"]),
    }


def render_report(results: list[dict[str, object]], secrets: tuple[str, ...] = ()) -> str:
    """The Markdown report. Upstream paths appear only inside code spans, redacted."""
    summary = summarize(results)
    lines = [
        "# Vendor skill radar",
        "",
        "New `SKILL.md` paths in allowlisted vendor repositories that "
        "`schemas/vendor-radar-baseline.json` does not record yet. Paths are upstream "
        "names only; no skill content was read.",
        "",
        f"- Repositories read: {summary['repos_checked']} of {len(results)}",
        f"- New skill paths: {summary['new_count']}",
        f"- Repositories that could not be read: {summary['repos_failed']}",
        f"- Repositories with a truncated listing: {summary['repos_truncated']}",
        "",
        "## New skill paths",
        "",
    ]
    with_new = [result for result in results if result["new"]]
    if not with_new:
        lines.append("None.")
        lines.append("")
    for result in with_new:
        branch = display_text(str(result["branch"]), secrets)
        lines.append(f"### {result['repository']} (branch `{branch}`): {len(result['new'])} new")
        lines.append("")
        lines.extend(f"- `{display_text(path, secrets)}`" for path in result["new"])
        lines.append("")
    problems = [result for result in results if result["error"] is not None or result["truncated"]]
    if problems:
        lines.append("## Incomplete results")
        lines.append("")
        for result in problems:
            if result["error"] is not None:
                lines.append(f"- {result['repository']}: not read. `{result['error']}`")
            else:
                lines.append(
                    f"- {result['repository']}: GitHub truncated the listing, so skills may be "
                    "missing from this report."
                )
        lines.append("")
    unchanged = [
        result for result in results
        if not result["new"] and result["error"] is None and not result["truncated"]
    ]
    lines.append("## No new skills")
    lines.append("")
    if not unchanged:
        lines.append("None.")
    lines.extend(
        f"- {result['repository']}: {result['known']} known skill path(s)" for result in unchanged
    )
    lines.append("")
    return "\n".join(lines)


def _resolve(path: Path | None, default: Path) -> Path:
    return path if path is not None else ROOT / default


def main(
    argv: list[str] | None = None,
    *,
    opener: Callable[..., object] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Report SKILL.md paths that allowlisted vendor repositories have added since the "
            "recorded baseline. Reads only Git Trees path listings; never reads or runs a skill."
        )
    )
    parser.add_argument(
        "--allowlist", type=Path, default=None,
        help=f"allowlisted organizations file (default: {DEFAULT_ALLOWLIST.as_posix()})",
    )
    parser.add_argument(
        "--baseline", type=Path, default=None,
        help=f"known skill paths file (default: {DEFAULT_BASELINE.as_posix()})",
    )
    parser.add_argument(
        "--fixtures", type=Path, default=None,
        help="read saved tree payloads named <owner>__<repo>.json from this directory "
             "instead of calling GitHub",
    )
    parser.add_argument("--out", type=Path, default=None, help="write the Markdown report here")
    parser.add_argument(
        "--summary-json", type=Path, default=None,
        help="write the JSON summary (has_new, new_count, repos_checked, ...) here",
    )
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or None
    secrets = (token,) if token else ()
    try:
        if args.fixtures is not None and not args.fixtures.is_dir():
            raise RadarError(f"fixtures directory {args.fixtures} does not exist")
        watched = load_allowlist(_resolve(args.allowlist, DEFAULT_ALLOWLIST))
        baseline = load_baseline(_resolve(args.baseline, DEFAULT_BASELINE))
    except RadarError as error:
        print(f"error: {display_text(str(error), secrets)}", file=sys.stderr)
        return 2

    results = discover(watched, baseline, fixtures=args.fixtures, token=token, opener=opener)
    summary = summarize(results)
    report = render_report(results, secrets)

    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8")
    else:
        sys.stdout.write(report)
    if args.summary_json is not None:
        args.summary_json.parent.mkdir(parents=True, exist_ok=True)
        args.summary_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    for result in results:
        if result["error"] is not None:
            print(f"error: {result['repository']}: {result['error']}", file=sys.stderr)
        elif result["truncated"]:
            print(f"error: {result['repository']}: listing was truncated", file=sys.stderr)
    print(
        f"vendor radar: {summary['new_count']} new skill path(s) across "
        f"{summary['repos_checked']} of {len(results)} repositories",
        file=sys.stderr,
    )
    return 1 if summary["repos_failed"] or summary["repos_truncated"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
