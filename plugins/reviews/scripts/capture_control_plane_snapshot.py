#!/usr/bin/env python3
"""Capture a read-only control-plane snapshot before a security audit.

Run this on the host before Phase 1 of a `security-audit` run. It records the
deployment controls an auditor cannot see in the source tree: GitHub branch
protection, rulesets, deployment environments, Actions variables and runners,
and (optionally) AWS IAM trust policies, API Gateway throttling, and CloudFront
security headers. The result is written atomically to
`<run-dir>/env/control-plane-snapshot.json` with mode 0644.

Every call is read-only, and the code checks that before it runs anything:

- GitHub: only `gh api --method GET`. No path containing `/secrets` is ever
  requested, so no secret value or secret name list is read. Actions variable
  values are kept only when neither the name nor the value looks like a secret.
- AWS: only the describe/list/get operations in `AWS_ALLOWED_OPERATIONS`. Secrets
  Manager and SSM Parameter Store are never called.

A missing CLI, an expired AWS SSO session, or a 403/404 from GitHub is recorded
as `unavailable` (or `not_configured`) for that section, and the script still
exits 0 so the rest of the snapshot is kept.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

SCHEMA_VERSION = 1
SNAPSHOT_FILENAME = "control-plane-snapshot.json"
DEFAULT_TIMEOUT = 20.0
DEFAULT_AWS_REGION = "us-east-1"
MAX_LIST_PAGES = 10
MAX_DETAIL_CHARS = 400
MAX_AWS_ROLES = 50

Runner = Callable[..., subprocess.CompletedProcess[str]]

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GITHUB_REMOTE_RE = re.compile(
    r"^(?:https?://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
HTTP_STATUS_RE = re.compile(r"\(HTTP (\d{3})\)")

# A variable whose name matches this is recorded by name only; its value is never kept.
SECRET_NAME_RE = re.compile(
    r"TOKEN|SECRET|KEY|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|PRIVATE|CERT|DSN|WEBHOOK",
    re.IGNORECASE,
)
# A value that looks like a credential is dropped even when the name looks harmless.
SECRET_VALUE_RE = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|sk-[A-Za-z0-9_-]{20,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|https?://[^/\s:@]+:[^/\s@]+@"
)
# Scrubbed from any error text before it is stored.
DETAIL_SCRUB_RE = re.compile(
    r"(?i)((?:token|secret|password|passwd|key|credential|authorization|cookie)\s*[=:]\s*)\S+"
)

# The only AWS operations this script may run. Everything else is refused before it runs.
AWS_ALLOWED_OPERATIONS: frozenset[tuple[str, str]] = frozenset(
    {
        ("sts", "get-caller-identity"),
        ("iam", "get-role"),
        ("iam", "list-roles"),
        ("iam", "list-attached-role-policies"),
        ("iam", "list-role-policies"),
        ("apigateway", "get-rest-apis"),
        ("apigateway", "get-stages"),
        ("apigateway", "get-usage-plans"),
        ("apigatewayv2", "get-apis"),
        ("apigatewayv2", "get-stages"),
        ("cloudfront", "list-distributions"),
        ("cloudfront", "get-distribution-config"),
        ("cloudfront", "get-response-headers-policy"),
    }
)
# Named explicitly so a later edit to the allowlist cannot add them by accident.
AWS_FORBIDDEN_OPERATIONS: frozenset[tuple[str, str]] = frozenset(
    {
        ("secretsmanager", "get-secret-value"),
        ("secretsmanager", "batch-get-secret-value"),
        ("ssm", "get-parameter"),
        ("ssm", "get-parameters"),
        ("ssm", "get-parameters-by-path"),
    }
)
GH_FORBIDDEN_SHORT_FLAGS = frozenset({"-f", "-F", "-X"})
GH_FORBIDDEN_LONG_FLAGS = frozenset({"--field", "--raw-field", "--input", "--method"})
GH_FORBIDDEN_FLAGS = GH_FORBIDDEN_SHORT_FLAGS | GH_FORBIDDEN_LONG_FLAGS
SECURITY_HEADER_KEYS = (
    "ContentSecurityPolicy",
    "StrictTransportSecurity",
    "FrameOptions",
    "ContentTypeOptions",
    "ReferrerPolicy",
    "XSSProtection",
)


class ReadOnlyViolation(RuntimeError):
    """A command that could write or read a secret was about to run."""


class CommandUnavailable(RuntimeError):
    """The CLI is missing, timed out, or returned an error."""

    def __init__(self, detail: str, *, http_status: int | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.http_status = http_status


def sanitize_detail(text: str) -> str:
    """Return error text safe to store: secrets scrubbed, whitespace collapsed, truncated."""
    cleaned = SECRET_VALUE_RE.sub("[redacted]", text or "")
    cleaned = DETAIL_SCRUB_RE.sub(r"\1[redacted]", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > MAX_DETAIL_CHARS:
        cleaned = cleaned[: MAX_DETAIL_CHARS - 3] + "..."
    return cleaned


def _strip_urls(value: object) -> object:
    """Drop API URL and node-id noise recursively; keep everything else unchanged."""
    if isinstance(value, Mapping):
        return {
            k: _strip_urls(v)
            for k, v in value.items()
            if not (k == "url" or k.endswith("_url") or k in ("node_id", "_links"))
        }
    if isinstance(value, list):
        return [_strip_urls(v) for v in value]
    return value


def _unavailable(exc: CommandUnavailable) -> dict[str, object]:
    out: dict[str, object] = {"status": "unavailable", "detail": sanitize_detail(exc.detail)}
    if exc.http_status is not None:
        out["http_status"] = exc.http_status
    return out


# --------------------------------------------------------------------------- GitHub


def assert_read_only_gh_path(path: str) -> None:
    """Refuse any GitHub API path that could expose a secret."""
    bare = path.split("?", 1)[0]
    if re.search(r"/secrets(?:/|$)", bare) or not bare.startswith("/"):
        raise ReadOnlyViolation(f"refusing GitHub API path {path!r}")


def build_gh_argv(path: str) -> list[str]:
    assert_read_only_gh_path(path)
    return ["gh", "api", "--method", "GET", "-H", "Accept: application/vnd.github+json", path]


def _is_forbidden_gh_flag(arg: str) -> bool:
    if arg in GH_FORBIDDEN_FLAGS:
        return True
    if any(arg.startswith(f"{flag}=") for flag in GH_FORBIDDEN_LONG_FLAGS):
        return True
    return any(arg.startswith(flag) for flag in GH_FORBIDDEN_SHORT_FLAGS)


def assert_read_only_gh_argv(argv: Sequence[str]) -> None:
    """Check a full `gh` argv: `gh api --method GET`, no body flags, no secret paths."""
    if list(argv[:4]) != ["gh", "api", "--method", "GET"]:
        raise ReadOnlyViolation(f"refusing non-GET gh command {list(argv)!r}")
    rest = list(argv[4:])
    if not rest:
        raise ValueError(f"missing GitHub API endpoint in gh command {list(argv)!r}")
    for flag in rest:
        if _is_forbidden_gh_flag(flag):
            raise ReadOnlyViolation(f"refusing gh flag {flag!r}")
    assert_read_only_gh_path(rest[-1])


class GitHubClient:
    def __init__(self, *, runner: Runner, timeout: float) -> None:
        self._runner = runner
        self._timeout = timeout

    def get(self, path: str) -> object:
        argv = build_gh_argv(path)
        assert_read_only_gh_argv(argv)
        try:
            proc = self._runner(
                argv, capture_output=True, text=True, check=False, timeout=self._timeout
            )
        except FileNotFoundError as exc:
            raise CommandUnavailable("gh CLI not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise CommandUnavailable(f"gh api timed out after {self._timeout:g}s") from exc
        if proc.returncode != 0:
            match = HTTP_STATUS_RE.search(proc.stderr or "")
            status = int(match.group(1)) if match else None
            raise CommandUnavailable(proc.stderr or "gh api failed", http_status=status)
        try:
            return json.loads(proc.stdout or "null")
        except json.JSONDecodeError as exc:
            raise CommandUnavailable("gh api returned non-JSON output") from exc

    def get_list(self, path: str, *, key: str | None, per_page: int) -> tuple[list[object], bool]:
        """GET a paged list. Returns (items, truncated)."""
        items: list[object] = []
        sep = "&" if "?" in path else "?"
        for page in range(1, MAX_LIST_PAGES + 1):
            data = self.get(f"{path}{sep}per_page={per_page}&page={page}")
            chunk = data.get(key, []) if key and isinstance(data, Mapping) else data
            if not isinstance(chunk, list):
                break
            items.extend(chunk)
            if len(chunk) < per_page:
                return items, False
        return items, True


def detect_github_repo(repo_dir: Path, *, runner: Runner, timeout: float) -> str | None:
    """Return `owner/name` from the `origin` remote of `repo_dir`, or None."""
    try:
        proc = runner(
            ["git", "-C", str(repo_dir), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    match = GITHUB_REMOTE_RE.match((proc.stdout or "").strip())
    return match.group("repo") if match else None


def redact_variable(entry: Mapping[str, object]) -> dict[str, object]:
    name = str(entry.get("name", ""))
    value = entry.get("value")
    out: dict[str, object] = {"name": name}
    for key in ("created_at", "updated_at"):
        if key in entry:
            out[key] = entry[key]
    if SECRET_NAME_RE.search(name):
        out["value_redacted"] = True
        out["redaction_reason"] = "secret_like_name"
    elif isinstance(value, str) and SECRET_VALUE_RE.search(value):
        out["value_redacted"] = True
        out["redaction_reason"] = "secret_like_value"
    else:
        out["value"] = value
    return out


def _environment_summary(env: Mapping[str, object]) -> dict[str, object]:
    rules: list[dict[str, object]] = []
    for rule in env.get("protection_rules") or []:
        if not isinstance(rule, Mapping):
            continue
        kept: dict[str, object] = {"type": rule.get("type")}
        for key in ("wait_timer", "prevent_self_review"):
            if key in rule:
                kept[key] = rule[key]
        if "reviewers" in rule:
            kept["reviewers"] = [
                {
                    "type": r.get("type"),
                    "id": (r.get("reviewer") or {}).get("id")
                    if isinstance(r.get("reviewer"), Mapping)
                    else None,
                }
                for r in rule.get("reviewers") or []
                if isinstance(r, Mapping)
            ]
        rules.append(kept)
    return {
        "name": env.get("name"),
        "deployment_branch_policy": env.get("deployment_branch_policy"),
        "protection_rules": rules,
    }


def collect_github(repo: str, *, runner: Runner, timeout: float) -> dict[str, object]:
    gh = GitHubClient(runner=runner, timeout=timeout)
    out: dict[str, object] = {"repo": repo}

    try:
        meta = gh.get(f"/repos/{repo}")
    except CommandUnavailable as exc:
        out.update(_unavailable(exc))
        return out
    meta = meta if isinstance(meta, Mapping) else {}
    out["status"] = "ok"
    out["metadata"] = {
        k: meta.get(k)
        for k in (
            "full_name",
            "visibility",
            "default_branch",
            "allow_auto_merge",
            "delete_branch_on_merge",
        )
    }
    default_branch = meta.get("default_branch")

    if isinstance(default_branch, str) and default_branch:
        try:
            protection = gh.get(f"/repos/{repo}/branches/{default_branch}/protection")
            out["default_branch_protection"] = {
                "status": "ok",
                "branch": default_branch,
                "protection": _strip_urls(protection),
            }
        except CommandUnavailable as exc:
            if exc.http_status == 404:
                out["default_branch_protection"] = {
                    "status": "not_configured",
                    "branch": default_branch,
                }
            else:
                out["default_branch_protection"] = _unavailable(exc)
    else:
        out["default_branch_protection"] = {"status": "unavailable", "detail": "no default branch"}

    try:
        listed, truncated = gh.get_list(
            f"/repos/{repo}/rulesets?includes_parents=true", key=None, per_page=100
        )
        rulesets: list[object] = []
        for item in listed:
            if not isinstance(item, Mapping) or not isinstance(item.get("id"), int):
                continue
            try:
                rulesets.append(_strip_urls(gh.get(f"/repos/{repo}/rulesets/{item['id']}")))
            except CommandUnavailable as exc:
                rulesets.append({"id": item["id"], "name": item.get("name"), **_unavailable(exc)})
        out["rulesets"] = {"status": "ok", "truncated": truncated, "rulesets": rulesets}
    except CommandUnavailable as exc:
        out["rulesets"] = _unavailable(exc)

    try:
        envs, truncated = gh.get_list(
            f"/repos/{repo}/environments", key="environments", per_page=100
        )
        out["environments"] = {
            "status": "ok",
            "truncated": truncated,
            "environments": [_environment_summary(e) for e in envs if isinstance(e, Mapping)],
        }
    except CommandUnavailable as exc:
        out["environments"] = _unavailable(exc)

    try:
        variables, truncated = gh.get_list(
            f"/repos/{repo}/actions/variables", key="variables", per_page=30
        )
        out["actions_variables"] = {
            "status": "ok",
            "truncated": truncated,
            "variables": [redact_variable(v) for v in variables if isinstance(v, Mapping)],
        }
    except CommandUnavailable as exc:
        out["actions_variables"] = _unavailable(exc)

    try:
        runners, truncated = gh.get_list(
            f"/repos/{repo}/actions/runners", key="runners", per_page=100
        )
        out["actions_runners"] = {
            "status": "ok",
            "truncated": truncated,
            "runners": [
                {
                    "name": r.get("name"),
                    "os": r.get("os"),
                    "status": r.get("status"),
                    "labels": [
                        lbl.get("name") for lbl in r.get("labels") or [] if isinstance(lbl, Mapping)
                    ],
                }
                for r in runners
                if isinstance(r, Mapping)
            ],
        }
    except CommandUnavailable as exc:
        out["actions_runners"] = _unavailable(exc)

    owner = repo.split("/", 1)[0]
    try:
        groups, truncated = gh.get_list(
            f"/orgs/{owner}/actions/runner-groups", key="runner_groups", per_page=100
        )
        out["actions_runner_groups"] = {
            "status": "ok",
            "truncated": truncated,
            "runner_groups": [
                {
                    k: g.get(k)
                    for k in (
                        "name",
                        "visibility",
                        "default",
                        "allows_public_repositories",
                        "restricted_to_workflows",
                    )
                }
                for g in groups
                if isinstance(g, Mapping)
            ],
        }
    except CommandUnavailable as exc:
        out["actions_runner_groups"] = _unavailable(exc)

    return out


# --------------------------------------------------------------------------- AWS


def assert_read_only_aws(service: str, operation: str) -> None:
    pair = (service, operation)
    if pair in AWS_FORBIDDEN_OPERATIONS or pair not in AWS_ALLOWED_OPERATIONS:
        raise ReadOnlyViolation(f"refusing AWS operation {service} {operation}")


class AwsClient:
    def __init__(self, *, profile: str, region: str, runner: Runner, timeout: float) -> None:
        self._profile = profile
        self._region = region
        self._runner = runner
        self._timeout = timeout

    def argv(self, service: str, operation: str, *args: str) -> list[str]:
        assert_read_only_aws(service, operation)
        return [
            "aws",
            "--profile",
            self._profile,
            "--region",
            self._region,
            "--output",
            "json",
            service,
            operation,
            *args,
        ]

    def call(self, service: str, operation: str, *args: str) -> Mapping[str, object]:
        argv = self.argv(service, operation, *args)
        env = dict(os.environ)
        env["AWS_PAGER"] = ""
        try:
            proc = self._runner(
                argv,
                capture_output=True,
                text=True,
                check=False,
                timeout=self._timeout,
                env=env,
            )
        except FileNotFoundError as exc:
            raise CommandUnavailable("aws CLI not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise CommandUnavailable(
                f"aws {service} {operation} timed out after {self._timeout:g}s"
            ) from exc
        if proc.returncode != 0:
            raise CommandUnavailable(proc.stderr or f"aws {service} {operation} failed")
        try:
            data = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise CommandUnavailable(f"aws {service} {operation} returned non-JSON") from exc
        return data if isinstance(data, Mapping) else {}


def _collect_iam_roles(
    aws: AwsClient, *, role_names: Sequence[str], role_prefix: str | None
) -> dict[str, object]:
    names: list[str] = []
    for name in role_names:
        if name not in names:
            names.append(name)
    if role_prefix:
        listed = aws.call("iam", "list-roles")
        for role in listed.get("Roles") or []:
            if isinstance(role, Mapping):
                name = str(role.get("RoleName", ""))
                if name.startswith(role_prefix) and name not in names:
                    names.append(name)
    truncated = len(names) > MAX_AWS_ROLES
    roles: list[dict[str, object]] = []
    for name in names[:MAX_AWS_ROLES]:
        try:
            role = aws.call("iam", "get-role", "--role-name", name).get("Role") or {}
            attached = aws.call("iam", "list-attached-role-policies", "--role-name", name)
            inline = aws.call("iam", "list-role-policies", "--role-name", name)
        except CommandUnavailable as exc:
            roles.append({"RoleName": name, **_unavailable(exc)})
            continue
        role = role if isinstance(role, Mapping) else {}
        roles.append(
            {
                "RoleName": role.get("RoleName", name),
                "Arn": role.get("Arn"),
                "AssumeRolePolicyDocument": role.get("AssumeRolePolicyDocument"),
                "AttachedPolicies": [
                    {"PolicyName": p.get("PolicyName"), "PolicyArn": p.get("PolicyArn")}
                    for p in attached.get("AttachedPolicies") or []
                    if isinstance(p, Mapping)
                ],
                "InlinePolicyNames": [
                    str(n) for n in inline.get("PolicyNames") or [] if isinstance(n, str)
                ],
            }
        )
    return {"status": "ok", "truncated": truncated, "roles": roles}


def _matches(value: object, needle: str | None) -> bool:
    return needle is None or (isinstance(value, str) and needle.lower() in value.lower())


def _collect_apigateway(aws: AwsClient, *, name_filter: str | None) -> dict[str, object]:
    rest_apis: list[dict[str, object]] | dict[str, object]
    kept_ids: set[str] = set()
    try:
        rest_apis = []
        for api in aws.call("apigateway", "get-rest-apis").get("items") or []:
            if not isinstance(api, Mapping) or not _matches(api.get("name"), name_filter):
                continue
            api_id = str(api.get("id", ""))
            entry: dict[str, object] = {"id": api_id, "name": api.get("name")}
            try:
                stages = aws.call("apigateway", "get-stages", "--rest-api-id", api_id)
                entry["stages"] = [
                    {
                        "stageName": s.get("stageName"),
                        "methodSettings": {
                            path: {
                                k: v.get(k)
                                for k in ("throttlingBurstLimit", "throttlingRateLimit")
                                if isinstance(v, Mapping) and k in v
                            }
                            for path, v in (s.get("methodSettings") or {}).items()
                        },
                    }
                    for s in stages.get("item") or []
                    if isinstance(s, Mapping)
                ]
            except CommandUnavailable as exc:
                entry["stages"] = _unavailable(exc)
            rest_apis.append(entry)
        kept_ids = {str(a["id"]) for a in rest_apis}
    except CommandUnavailable as exc:
        rest_apis = _unavailable(exc)
    usage_plans: list[dict[str, object]] | dict[str, object]
    try:
        usage_plans = []
        for plan in aws.call("apigateway", "get-usage-plans").get("items") or []:
            if not isinstance(plan, Mapping):
                continue
            api_stages = [s for s in plan.get("apiStages") or [] if isinstance(s, Mapping)]
            if name_filter is not None and not any(
                str(s.get("apiId")) in kept_ids for s in api_stages
            ):
                continue
            usage_plans.append(
                {
                    "id": plan.get("id"),
                    "name": plan.get("name"),
                    "throttle": plan.get("throttle"),
                    "quota": plan.get("quota"),
                    "apiStages": [
                        {"apiId": s.get("apiId"), "stage": s.get("stage")} for s in api_stages
                    ],
                }
            )
    except CommandUnavailable as exc:
        usage_plans = _unavailable(exc)

    http_apis: list[dict[str, object]] | dict[str, object]
    try:
        http_apis = []
        for api in aws.call("apigatewayv2", "get-apis").get("Items") or []:
            if not isinstance(api, Mapping) or not _matches(api.get("Name"), name_filter):
                continue
            api_id = str(api.get("ApiId", ""))
            entry = {
                "ApiId": api_id,
                "Name": api.get("Name"),
                "ProtocolType": api.get("ProtocolType"),
            }
            try:
                stages = aws.call("apigatewayv2", "get-stages", "--api-id", api_id)
                entry["Stages"] = [
                    {
                        "StageName": s.get("StageName"),
                        "DefaultRouteSettings": s.get("DefaultRouteSettings"),
                        "RouteSettings": s.get("RouteSettings"),
                    }
                    for s in stages.get("Items") or []
                    if isinstance(s, Mapping)
                ]
            except CommandUnavailable as exc:
                entry["Stages"] = _unavailable(exc)
            http_apis.append(entry)
    except CommandUnavailable as exc:
        http_apis = _unavailable(exc)

    return {
        "status": "ok",
        "rest_apis": rest_apis,
        "usage_plans": usage_plans,
        "http_apis": http_apis,
    }


def _collect_cloudfront(aws: AwsClient, *, comment_filter: str | None) -> dict[str, object]:
    listed = aws.call("cloudfront", "list-distributions").get("DistributionList") or {}
    items = listed.get("Items") or [] if isinstance(listed, Mapping) else []
    policies: dict[str, object] = {}
    distributions: list[dict[str, object]] = []
    for dist in items:
        if not isinstance(dist, Mapping) or not _matches(dist.get("Comment"), comment_filter):
            continue
        dist_id = str(dist.get("Id", ""))
        entry: dict[str, object] = {
            "Id": dist_id,
            "DomainName": dist.get("DomainName"),
            "Comment": dist.get("Comment"),
        }
        try:
            config = aws.call("cloudfront", "get-distribution-config", "--id", dist_id)
        except CommandUnavailable as exc:
            entry["config"] = _unavailable(exc)
            distributions.append(entry)
            continue
        dist_config = config.get("DistributionConfig") or {}
        behavior = (
            dist_config.get("DefaultCacheBehavior") or {}
            if isinstance(dist_config, Mapping)
            else {}
        )
        policy_id = (
            behavior.get("ResponseHeadersPolicyId") if isinstance(behavior, Mapping) else None
        )
        entry["ResponseHeadersPolicyId"] = policy_id
        if isinstance(policy_id, str) and policy_id:
            if policy_id not in policies:
                try:
                    resp = aws.call("cloudfront", "get-response-headers-policy", "--id", policy_id)
                    policy = resp.get("ResponseHeadersPolicy") or {}
                    cfg = (
                        policy.get("ResponseHeadersPolicyConfig") or {}
                        if isinstance(policy, Mapping)
                        else {}
                    )
                    security = (
                        cfg.get("SecurityHeadersConfig") or {} if isinstance(cfg, Mapping) else {}
                    )
                    policies[policy_id] = {
                        "Name": cfg.get("Name") if isinstance(cfg, Mapping) else None,
                        "SecurityHeadersConfig": {
                            k: security.get(k)
                            for k in SECURITY_HEADER_KEYS
                            if isinstance(security, Mapping) and k in security
                        },
                    }
                except CommandUnavailable as exc:
                    policies[policy_id] = _unavailable(exc)
            entry["ResponseHeadersPolicy"] = policies[policy_id]
        distributions.append(entry)
    return {"status": "ok", "distributions": distributions}


def collect_aws(
    *,
    profile: str,
    region: str,
    role_names: Sequence[str],
    role_prefix: str | None,
    apigw_name_filter: str | None,
    cloudfront_comment_filter: str | None,
    runner: Runner,
    timeout: float,
) -> dict[str, object]:
    aws = AwsClient(profile=profile, region=region, runner=runner, timeout=timeout)
    try:
        identity = aws.call("sts", "get-caller-identity")
    except CommandUnavailable as exc:
        return {
            "status": "unavailable",
            "reason": "sso_expired_or_unauthenticated",
            "profile": profile,
            "detail": sanitize_detail(exc.detail),
        }
    out: dict[str, object] = {
        "status": "ok",
        "profile": profile,
        "region": region,
        "caller_identity": {"Account": identity.get("Account"), "Arn": identity.get("Arn")},
    }
    if role_names or role_prefix:
        try:
            out["iam_roles"] = _collect_iam_roles(
                aws, role_names=role_names, role_prefix=role_prefix
            )
        except CommandUnavailable as exc:
            out["iam_roles"] = _unavailable(exc)
    else:
        out["iam_roles"] = {"status": "skipped", "reason": "no --aws-role or --aws-role-prefix"}
    try:
        out["api_gateway"] = _collect_apigateway(aws, name_filter=apigw_name_filter)
    except CommandUnavailable as exc:
        out["api_gateway"] = _unavailable(exc)
    try:
        out["cloudfront"] = _collect_cloudfront(aws, comment_filter=cloudfront_comment_filter)
    except CommandUnavailable as exc:
        out["cloudfront"] = _unavailable(exc)
    return out


# --------------------------------------------------------------------------- output


def write_snapshot_atomically(env_dir: Path, payload: Mapping[str, object]) -> Path:
    """Write the snapshot through a temp file in the same directory, then rename."""
    env_dir.mkdir(parents=True, exist_ok=True)
    target = env_dir / SNAPSHOT_FILENAME
    fd, tmp_name = tempfile.mkstemp(prefix=".control-plane-snapshot.", suffix=".tmp", dir=env_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
    return target


def capture_snapshot(
    *,
    run_dir: Path,
    repo: str | None = None,
    repo_dir: Path | None = None,
    aws_profile: str | None = None,
    aws_region: str = DEFAULT_AWS_REGION,
    aws_roles: Sequence[str] = (),
    aws_role_prefix: str | None = None,
    apigw_name_filter: str | None = None,
    cloudfront_comment_filter: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    runner: Runner = subprocess.run,
) -> dict[str, object]:
    resolved_repo = repo
    repo_source = "argument" if repo else None
    if resolved_repo is None and repo_dir is not None:
        resolved_repo = detect_github_repo(repo_dir, runner=runner, timeout=timeout)
        repo_source = "git_remote" if resolved_repo else None

    github: dict[str, object]
    if resolved_repo is None:
        github = {"status": "skipped", "reason": "no --repo and no GitHub origin remote"}
    elif not REPO_RE.fullmatch(resolved_repo):
        github = {"status": "unavailable", "detail": f"invalid repo {resolved_repo!r}"}
    else:
        github = collect_github(resolved_repo, runner=runner, timeout=timeout)
        github["repo_source"] = repo_source

    aws: dict[str, object]
    if aws_profile:
        aws = collect_aws(
            profile=aws_profile,
            region=aws_region,
            role_names=aws_roles,
            role_prefix=aws_role_prefix,
            apigw_name_filter=apigw_name_filter,
            cloudfront_comment_filter=cloudfront_comment_filter,
            runner=runner,
            timeout=timeout,
        )
    else:
        aws = {"status": "skipped", "reason": "no --aws-profile"}

    payload: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "captured_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "read_only": True,
        "github": github,
        "aws": aws,
    }
    env_dir = Path(run_dir).expanduser().resolve() / "env"
    write_snapshot_atomically(env_dir, payload)
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Write a read-only GitHub and AWS control-plane snapshot to "
            "<run-dir>/env/control-plane-snapshot.json before a security audit."
        )
    )
    parser.add_argument("--run-dir", required=True, type=Path, help="Audit run directory.")
    parser.add_argument("--repo", help="GitHub repository as owner/name.")
    parser.add_argument(
        "--repo-dir",
        type=Path,
        help="Local checkout; its origin remote supplies --repo when --repo is omitted.",
    )
    parser.add_argument("--aws-profile", help="AWS CLI profile. AWS is skipped without it.")
    parser.add_argument("--aws-region", default=DEFAULT_AWS_REGION)
    parser.add_argument(
        "--aws-role", action="append", default=[], help="IAM role name to record (repeatable)."
    )
    parser.add_argument(
        "--aws-role-prefix", help="Record every IAM role whose name starts with this."
    )
    parser.add_argument(
        "--apigw-name-filter", help="Keep only API Gateway APIs whose name contains this."
    )
    parser.add_argument(
        "--cloudfront-comment-filter",
        help="Keep only CloudFront distributions whose comment contains this.",
    )
    parser.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT, help="Seconds per CLI call (default 20)."
    )
    return parser


def main(argv: Sequence[str] | None = None, *, runner: Runner = subprocess.run) -> int:
    args = build_parser().parse_args(argv)
    if args.repo and not REPO_RE.fullmatch(args.repo):
        print(f"error: --repo must be owner/name, got {args.repo!r}", file=sys.stderr)
        return 2
    if args.timeout <= 0:
        print("error: --timeout must be positive", file=sys.stderr)
        return 2
    try:
        payload = capture_snapshot(
            run_dir=args.run_dir,
            repo=args.repo,
            repo_dir=args.repo_dir,
            aws_profile=args.aws_profile,
            aws_region=args.aws_region,
            aws_roles=args.aws_role,
            aws_role_prefix=args.aws_role_prefix,
            apigw_name_filter=args.apigw_name_filter,
            cloudfront_comment_filter=args.cloudfront_comment_filter,
            timeout=args.timeout,
            runner=runner,
        )
    except ReadOnlyViolation as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    summary = {
        "snapshot": str(Path(args.run_dir).expanduser().resolve() / "env" / SNAPSHOT_FILENAME),
        "github": payload["github"].get("status") if isinstance(payload["github"], dict) else None,
        "aws": payload["aws"].get("status") if isinstance(payload["aws"], dict) else None,
    }
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
