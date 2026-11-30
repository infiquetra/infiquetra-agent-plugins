"""Unit tests for plugins/reviews/scripts/capture_control_plane_snapshot.py (mocked CLIs)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = ROOT / "plugins" / "reviews" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import capture_control_plane_snapshot as snap  # noqa: E402

REPO = "example-org/example-app"
FAKE_GH_TOKEN = "ghp_" + "A" * 36
FAKE_AWS_KEY = "AKIA" + "B" * 16

GhResponse = object  # JSON payload, or an int HTTP error status
AwsResponse = object  # JSON payload, a callable(args) -> payload, or (returncode, stderr)


class FakeCli:
    """`subprocess.run` stand-in for `gh`, `aws`, and `git`; records every argv."""

    def __init__(
        self,
        *,
        gh: Mapping[str, GhResponse] | None = None,
        aws: Mapping[tuple[str, str], AwsResponse] | None = None,
        git_remote: str | None = None,
        missing: frozenset[str] = frozenset(),
    ) -> None:
        self.gh = dict(gh or {})
        self.aws = dict(aws or {})
        self.git_remote = git_remote
        self.missing = missing
        self.calls: list[list[str]] = []
        self.envs: list[Mapping[str, str] | None] = []

    def __call__(self, argv, **kwargs):  # type: ignore[no-untyped-def]
        argv = list(argv)
        self.calls.append(argv)
        self.envs.append(kwargs.get("env"))
        if argv[0] in self.missing:
            raise FileNotFoundError(argv[0])
        if argv[0] == "git":
            if self.git_remote is None:
                return subprocess.CompletedProcess(argv, 2, "", "fatal: no such remote")
            return subprocess.CompletedProcess(argv, 0, self.git_remote + "\n", "")
        if argv[0] == "gh":
            path = argv[-1].split("?", 1)[0]
            resp = self.gh.get(path, 404)
            if isinstance(resp, int):
                label = {403: "Forbidden", 404: "Not Found"}.get(resp, "Error")
                return subprocess.CompletedProcess(argv, 1, "", f"gh: {label} (HTTP {resp})\n")
            return subprocess.CompletedProcess(argv, 0, json.dumps(resp), "")
        if argv[0] == "aws":
            service, operation, args = argv[7], argv[8], argv[9:]
            resp = self.aws.get((service, operation))
            if resp is None:
                return subprocess.CompletedProcess(argv, 254, "", f"no fake for {service}")
            if callable(resp):
                resp = resp(args)
            if isinstance(resp, tuple):
                return subprocess.CompletedProcess(argv, resp[0], "", resp[1])
            return subprocess.CompletedProcess(argv, 0, json.dumps(resp), "")
        raise AssertionError(f"unexpected command {argv}")


def _github_ok() -> dict[str, GhResponse]:
    base = f"/repos/{REPO}"
    return {
        base: {
            "full_name": REPO,
            "visibility": "private",
            "default_branch": "main",
            "allow_auto_merge": True,
            "delete_branch_on_merge": True,
            "owner": {"login": "example-org"},
            "url": "https://api.github.com/repos/example-org/example-app",
        },
        f"{base}/branches/main/protection": {
            "url": "https://api.github.com/x",
            "required_status_checks": {"strict": True, "contexts": ["ci"], "contexts_url": "u"},
            "enforce_admins": {"enabled": True, "url": "u"},
            "allow_force_pushes": {"enabled": False},
        },
        f"{base}/rulesets": [{"id": 7, "name": "main-guard"}],
        f"{base}/rulesets/7": {
            "id": 7,
            "name": "main-guard",
            "enforcement": "active",
            "rules": [{"type": "pull_request"}, {"type": "non_fast_forward"}],
            "bypass_actors": [{"actor_id": 5, "actor_type": "Team", "bypass_mode": "always"}],
            "_links": {"self": {"href": "u"}},
            "node_id": "RRS_x",
        },
        f"{base}/environments": {
            "total_count": 1,
            "environments": [
                {
                    "name": "production",
                    "deployment_branch_policy": {
                        "protected_branches": True,
                        "custom_branch_policies": False,
                    },
                    "protection_rules": [
                        {"type": "wait_timer", "wait_timer": 10, "id": 1},
                        {
                            "type": "required_reviewers",
                            "prevent_self_review": True,
                            "reviewers": [
                                {
                                    "type": "User",
                                    "reviewer": {"id": 42, "login": "example-user", "email": "x"},
                                }
                            ],
                        },
                    ],
                }
            ],
        },
        f"{base}/actions/variables": {
            "total_count": 6,
            "variables": [
                {"name": "AWS_REGION", "value": "us-east-1", "updated_at": "2026-11-01"},
                {"name": "DEPLOY_ROLE_NAME", "value": "example-deploy-role"},
                {"name": "NPM_TOKEN_HINT", "value": "not-really-a-token-name-match"},
                {"name": "SENTRY_DSN", "value": "https://abc@example.invalid/1"},
                {"name": "SLACK_WEBHOOK_URL", "value": "https://hooks.example.invalid/T/B/x"},
                {"name": "BUILD_LABEL", "value": FAKE_GH_TOKEN},
            ],
        },
        f"{base}/actions/runners": {
            "total_count": 1,
            "runners": [
                {
                    "id": 3,
                    "name": "example-runner",
                    "os": "Linux",
                    "status": "online",
                    "busy": False,
                    "labels": [{"id": 1, "name": "self-hosted"}, {"id": 2, "name": "x64"}],
                }
            ],
        },
        "/orgs/example-org/actions/runner-groups": {
            "total_count": 1,
            "runner_groups": [
                {
                    "id": 1,
                    "name": "Default",
                    "visibility": "all",
                    "default": True,
                    "allows_public_repositories": False,
                    "restricted_to_workflows": False,
                    "runners_url": "u",
                }
            ],
        },
    }


def _aws_ok() -> dict[tuple[str, str], AwsResponse]:
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {
                    "Federated": "arn:aws:iam::111122223333:oidc-provider/token.actions.githubusercontent.com"
                },
                "Action": "sts:AssumeRoleWithWebIdentity",
                "Condition": {
                    "StringLike": {"token.actions.githubusercontent.com:sub": f"repo:{REPO}:*"}
                },
            }
        ],
    }

    def _get_role(args: list[str]) -> object:
        name = args[args.index("--role-name") + 1]
        return {
            "Role": {
                "RoleName": name,
                "Arn": f"arn:aws:iam::111122223333:role/{name}",
                "AssumeRolePolicyDocument": trust,
                "RoleId": "AROAEXAMPLE",
            }
        }

    return {
        ("sts", "get-caller-identity"): {
            "UserId": "AROAEXAMPLE:session",
            "Account": "111122223333",
            "Arn": "arn:aws:sts::111122223333:assumed-role/ExampleAudit/session",
        },
        ("iam", "list-roles"): {
            "Roles": [
                {"RoleName": "example-gha-deploy"},
                {"RoleName": "example-gha-readonly"},
                {"RoleName": "unrelated-role"},
            ]
        },
        ("iam", "get-role"): _get_role,
        ("iam", "list-attached-role-policies"): {
            "AttachedPolicies": [
                {
                    "PolicyName": "ExampleDeploy",
                    "PolicyArn": "arn:aws:iam::aws:policy/ExampleDeploy",
                }
            ]
        },
        ("iam", "list-role-policies"): {"PolicyNames": ["inline-s3"]},
        ("apigateway", "get-rest-apis"): {
            "items": [{"id": "r1", "name": "example-app-api"}, {"id": "r2", "name": "other"}]
        },
        ("apigateway", "get-stages"): {
            "item": [
                {
                    "stageName": "prod",
                    "methodSettings": {
                        "*/*": {
                            "throttlingBurstLimit": 50,
                            "throttlingRateLimit": 20.0,
                            "loggingLevel": "INFO",
                        }
                    },
                }
            ]
        },
        ("apigateway", "get-usage-plans"): {
            "items": [
                {
                    "id": "u1",
                    "name": "example-plan",
                    "throttle": {"burstLimit": 10, "rateLimit": 5.0},
                    "quota": {"limit": 1000, "period": "DAY"},
                    "apiStages": [{"apiId": "r1", "stage": "prod"}],
                },
                {"id": "u2", "name": "other-plan", "apiStages": [{"apiId": "r2", "stage": "x"}]},
            ]
        },
        ("apigatewayv2", "get-apis"): {
            "Items": [{"ApiId": "h1", "Name": "example-app-http", "ProtocolType": "HTTP"}]
        },
        ("apigatewayv2", "get-stages"): {
            "Items": [
                {
                    "StageName": "$default",
                    "DefaultRouteSettings": {
                        "ThrottlingBurstLimit": 100,
                        "ThrottlingRateLimit": 50.0,
                    },
                    "RouteSettings": {"POST /pay": {"ThrottlingBurstLimit": 5}},
                }
            ]
        },
        ("cloudfront", "list-distributions"): {
            "DistributionList": {
                "Items": [
                    {"Id": "E1", "DomainName": "d1.cloudfront.net", "Comment": "example-app web"},
                    {"Id": "E2", "DomainName": "d2.cloudfront.net", "Comment": "something else"},
                ]
            }
        },
        ("cloudfront", "get-distribution-config"): {
            "ETag": "x",
            "DistributionConfig": {"DefaultCacheBehavior": {"ResponseHeadersPolicyId": "P1"}},
        },
        ("cloudfront", "get-response-headers-policy"): {
            "ResponseHeadersPolicy": {
                "Id": "P1",
                "ResponseHeadersPolicyConfig": {
                    "Name": "example-security-headers",
                    "SecurityHeadersConfig": {
                        "ContentSecurityPolicy": {
                            "Override": True,
                            "ContentSecurityPolicy": "default-src 'self'",
                        },
                        "StrictTransportSecurity": {
                            "Override": True,
                            "AccessControlMaxAgeSec": 63072000,
                            "IncludeSubdomains": True,
                            "Preload": True,
                        },
                        "FrameOptions": {"Override": True, "FrameOption": "DENY"},
                    },
                },
            }
        },
    }


class _TmpRunDir(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir = Path(self._tmp.name) / "run"

    def snapshot(self) -> dict[str, object]:
        path = self.run_dir / "env" / snap.SNAPSHOT_FILENAME
        return json.loads(path.read_text(encoding="utf-8"))

    def run_main(self, cli: FakeCli, *extra: str) -> int:
        return snap.main(["--run-dir", str(self.run_dir), *extra], runner=cli)


class GitHubCollectorTests(_TmpRunDir):
    def test_happy_path_records_every_section_and_writes_0644_atomically(self) -> None:
        cli = FakeCli(gh=_github_ok())
        self.assertEqual(self.run_main(cli, "--repo", REPO), 0)
        path = self.run_dir / "env" / snap.SNAPSHOT_FILENAME
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), [snap.SNAPSHOT_FILENAME])
        data = self.snapshot()
        self.assertTrue(data["read_only"])
        gh = data["github"]
        self.assertEqual(gh["status"], "ok")
        self.assertEqual(gh["repo_source"], "argument")
        self.assertEqual(
            gh["metadata"],
            {
                "full_name": REPO,
                "visibility": "private",
                "default_branch": "main",
                "allow_auto_merge": True,
                "delete_branch_on_merge": True,
            },
        )
        protection = gh["default_branch_protection"]
        self.assertEqual(protection["status"], "ok")
        self.assertNotIn("url", protection["protection"])
        self.assertNotIn("contexts_url", protection["protection"]["required_status_checks"])
        self.assertTrue(protection["protection"]["enforce_admins"]["enabled"])
        ruleset = gh["rulesets"]["rulesets"][0]
        self.assertEqual(ruleset["rules"][0]["type"], "pull_request")
        self.assertNotIn("_links", ruleset)
        self.assertNotIn("node_id", ruleset)
        env = gh["environments"]["environments"][0]
        self.assertEqual(env["name"], "production")
        reviewers = env["protection_rules"][1]["reviewers"]
        self.assertEqual(reviewers, [{"type": "User", "id": 42}])
        self.assertEqual(env["protection_rules"][0], {"type": "wait_timer", "wait_timer": 10})
        runner = gh["actions_runners"]["runners"][0]
        self.assertEqual(
            runner,
            {
                "name": "example-runner",
                "os": "Linux",
                "status": "online",
                "labels": ["self-hosted", "x64"],
            },
        )
        group = gh["actions_runner_groups"]["runner_groups"][0]
        self.assertEqual(group["name"], "Default")
        self.assertNotIn("runners_url", group)
        self.assertEqual(data["aws"], {"status": "skipped", "reason": "no --aws-profile"})

    def test_403_and_404_degrade_per_section_and_still_exit_zero(self) -> None:
        responses = _github_ok()
        base = f"/repos/{REPO}"
        responses[f"{base}/branches/main/protection"] = 404
        responses[f"{base}/rulesets"] = 403
        responses[f"{base}/actions/runners"] = 403
        responses[f"{base}/actions/variables"] = 403
        del responses["/orgs/example-org/actions/runner-groups"]  # 404
        cli = FakeCli(gh=responses)
        self.assertEqual(self.run_main(cli, "--repo", REPO), 0)
        gh = self.snapshot()["github"]
        self.assertEqual(gh["status"], "ok")
        self.assertEqual(
            gh["default_branch_protection"], {"status": "not_configured", "branch": "main"}
        )
        for section in ("rulesets", "actions_runners", "actions_variables"):
            with self.subTest(section=section):
                self.assertEqual(gh[section]["status"], "unavailable")
                self.assertEqual(gh[section]["http_status"], 403)
        self.assertEqual(gh["actions_runner_groups"]["http_status"], 404)
        self.assertEqual(gh["environments"]["status"], "ok")

    def test_repo_level_failure_and_missing_gh_are_unavailable_not_fatal(self) -> None:
        cli = FakeCli(gh={f"/repos/{REPO}": 404})
        self.assertEqual(self.run_main(cli, "--repo", REPO), 0)
        self.assertEqual(self.snapshot()["github"]["status"], "unavailable")
        self.assertEqual(self.snapshot()["github"]["http_status"], 404)

        cli = FakeCli(missing=frozenset({"gh"}))
        self.assertEqual(self.run_main(cli, "--repo", REPO), 0)
        self.assertEqual(self.snapshot()["github"]["detail"], "gh CLI not found")

    def test_repo_is_detected_from_the_repo_dir_origin_remote(self) -> None:
        for remote in (
            "https://github.com/example-org/example-app.git",
            "git@github.com:example-org/example-app.git",
            "ssh://git@github.com/example-org/example-app",
        ):
            with self.subTest(remote=remote):
                cli = FakeCli(gh=_github_ok(), git_remote=remote)
                self.assertEqual(self.run_main(cli, "--repo-dir", self._tmp.name), 0)
                gh = self.snapshot()["github"]
                self.assertEqual((gh["repo"], gh["repo_source"]), (REPO, "git_remote"))
                self.assertEqual(cli.calls[0][:3], ["git", "-C", self._tmp.name])

        cli = FakeCli(git_remote="https://gitlab.example.invalid/x/y.git")
        self.assertEqual(self.run_main(cli, "--repo-dir", self._tmp.name), 0)
        self.assertEqual(self.snapshot()["github"]["status"], "skipped")

    def test_invalid_repo_argument_exits_two_without_calling_anything(self) -> None:
        cli = FakeCli()
        self.assertEqual(self.run_main(cli, "--repo", "not a repo"), 2)
        self.assertEqual(cli.calls, [])


class RedactionTests(_TmpRunDir):
    def test_secret_like_names_and_values_never_reach_the_snapshot(self) -> None:
        cli = FakeCli(gh=_github_ok())
        self.assertEqual(self.run_main(cli, "--repo", REPO), 0)
        text = (self.run_dir / "env" / snap.SNAPSHOT_FILENAME).read_text(encoding="utf-8")
        variables = {
            v["name"]: v for v in self.snapshot()["github"]["actions_variables"]["variables"]
        }
        self.assertEqual(variables["AWS_REGION"]["value"], "us-east-1")
        self.assertEqual(variables["DEPLOY_ROLE_NAME"]["value"], "example-deploy-role")
        for name in ("NPM_TOKEN_HINT", "SENTRY_DSN", "SLACK_WEBHOOK_URL"):
            with self.subTest(name=name):
                self.assertNotIn("value", variables[name])
                self.assertTrue(variables[name]["value_redacted"])
                self.assertEqual(variables[name]["redaction_reason"], "secret_like_name")
        self.assertEqual(variables["BUILD_LABEL"]["redaction_reason"], "secret_like_value")
        for leaked in (
            FAKE_GH_TOKEN,
            "not-really-a-token-name-match",
            "abc@example.invalid",
            "hooks.example.invalid",
        ):
            with self.subTest(leaked=leaked):
                self.assertNotIn(leaked, text)

    def test_name_pattern_covers_every_required_keyword(self) -> None:
        for word in (
            "TOKEN",
            "SECRET",
            "KEY",
            "PASSWORD",
            "PASSWD",
            "CREDENTIAL",
            "AUTH",
            "COOKIE",
            "PRIVATE",
            "CERT",
            "DSN",
            "WEBHOOK",
        ):
            with self.subTest(word=word):
                entry = snap.redact_variable({"name": f"example_{word.lower()}_x", "value": "v"})
                self.assertTrue(entry["value_redacted"])
                self.assertNotIn("value", entry)

    def test_error_detail_is_scrubbed_and_truncated(self) -> None:
        detail = snap.sanitize_detail(
            f"failed token={FAKE_GH_TOKEN} key: {FAKE_AWS_KEY} password=hunter2 " + "x" * 900
        )
        self.assertNotIn(FAKE_GH_TOKEN, detail)
        self.assertNotIn(FAKE_AWS_KEY, detail)
        self.assertNotIn("hunter2", detail)
        self.assertLessEqual(len(detail), snap.MAX_DETAIL_CHARS)


class AwsCollectorTests(_TmpRunDir):
    def _run(self, cli: FakeCli, *extra: str) -> dict[str, object]:
        code = self.run_main(
            cli,
            "--repo",
            REPO,
            "--aws-profile",
            "example-audit",
            "--aws-role",
            "example-explicit-role",
            "--aws-role-prefix",
            "example-gha-",
            *extra,
        )
        self.assertEqual(code, 0)
        return self.snapshot()

    def test_happy_path_records_identity_iam_apigw_and_cloudfront(self) -> None:
        cli = FakeCli(gh=_github_ok(), aws=_aws_ok())
        data = self._run(
            cli,
            "--apigw-name-filter",
            "example-app",
            "--cloudfront-comment-filter",
            "EXAMPLE-APP",
        )
        aws = data["aws"]
        self.assertEqual(aws["status"], "ok")
        self.assertEqual(
            aws["caller_identity"],
            {
                "Account": "111122223333",
                "Arn": "arn:aws:sts::111122223333:assumed-role/ExampleAudit/session",
            },
        )
        roles = aws["iam_roles"]["roles"]
        self.assertEqual(
            [r["RoleName"] for r in roles],
            ["example-explicit-role", "example-gha-deploy", "example-gha-readonly"],
        )
        trust = roles[1]["AssumeRolePolicyDocument"]["Statement"][0]
        self.assertEqual(trust["Action"], "sts:AssumeRoleWithWebIdentity")
        self.assertIn("token.actions.githubusercontent.com", trust["Principal"]["Federated"])
        self.assertEqual(roles[1]["AttachedPolicies"][0]["PolicyName"], "ExampleDeploy")
        self.assertEqual(roles[1]["InlinePolicyNames"], ["inline-s3"])
        self.assertNotIn("RoleId", roles[1])

        apigw = aws["api_gateway"]
        self.assertEqual([a["name"] for a in apigw["rest_apis"]], ["example-app-api"])
        self.assertEqual(
            apigw["rest_apis"][0]["stages"][0]["methodSettings"]["*/*"],
            {"throttlingBurstLimit": 50, "throttlingRateLimit": 20.0},
        )
        self.assertEqual([p["id"] for p in apigw["usage_plans"]], ["u1"])
        self.assertEqual(apigw["usage_plans"][0]["quota"]["limit"], 1000)
        http_stage = apigw["http_apis"][0]["Stages"][0]
        self.assertEqual(http_stage["DefaultRouteSettings"]["ThrottlingRateLimit"], 50.0)
        self.assertEqual(http_stage["RouteSettings"]["POST /pay"]["ThrottlingBurstLimit"], 5)

        dists = aws["cloudfront"]["distributions"]
        self.assertEqual([d["Id"] for d in dists], ["E1"])
        headers = dists[0]["ResponseHeadersPolicy"]["SecurityHeadersConfig"]
        self.assertEqual(headers["FrameOptions"]["FrameOption"], "DENY")
        self.assertEqual(headers["StrictTransportSecurity"]["AccessControlMaxAgeSec"], 63072000)
        self.assertIn("default-src", headers["ContentSecurityPolicy"]["ContentSecurityPolicy"])

        aws_calls = [c for c in cli.calls if c[0] == "aws"]
        self.assertEqual(aws_calls[0][7:9], ["sts", "get-caller-identity"])
        for call in aws_calls:
            self.assertEqual(
                call[1:7],
                ["--profile", "example-audit", "--region", "us-east-1", "--output", "json"],
            )
        for env in (e for c, e in zip(cli.calls, cli.envs) if c[0] == "aws"):
            self.assertEqual(env["AWS_PAGER"], "")

    def test_sso_expired_records_unavailable_and_keeps_github(self) -> None:
        aws = {
            ("sts", "get-caller-identity"): (
                255,
                "Error when retrieving token from sso: Token has expired and refresh failed",
            )
        }
        cli = FakeCli(gh=_github_ok(), aws=aws)
        data = self._run(cli)
        self.assertEqual(
            {k: data["aws"][k] for k in ("status", "reason", "profile")},
            {
                "status": "unavailable",
                "reason": "sso_expired_or_unauthenticated",
                "profile": "example-audit",
            },
        )
        self.assertIn("Token has expired", data["aws"]["detail"])
        self.assertEqual(data["github"]["status"], "ok")
        self.assertEqual(
            [c[7:9] for c in cli.calls if c[0] == "aws"], [["sts", "get-caller-identity"]]
        )

    def test_missing_aws_cli_is_unavailable_and_exits_zero(self) -> None:
        cli = FakeCli(gh=_github_ok(), missing=frozenset({"aws"}))
        data = self._run(cli)
        self.assertEqual(data["aws"]["reason"], "sso_expired_or_unauthenticated")
        self.assertEqual(data["aws"]["detail"], "aws CLI not found")

    def test_one_failing_service_does_not_drop_the_others(self) -> None:
        responses = _aws_ok()
        responses[("cloudfront", "list-distributions")] = (254, "AccessDenied")
        cli = FakeCli(gh=_github_ok(), aws=responses)
        aws = self._run(cli)["aws"]
        self.assertEqual(aws["cloudfront"]["status"], "unavailable")
        self.assertEqual(aws["api_gateway"]["status"], "ok")
        self.assertEqual(aws["iam_roles"]["status"], "ok")

    def test_apigateway_v1_failure_still_collects_http_apis(self) -> None:
        for extra in ((), ("--apigw-name-filter", "example-app")):
            with self.subTest(extra=extra):
                responses = _aws_ok()
                responses[("apigateway", "get-rest-apis")] = (254, "AccessDeniedException")
                cli = FakeCli(gh=_github_ok(), aws=responses)
                apigw = self._run(cli, *extra)["aws"]["api_gateway"]
                self.assertEqual(apigw["status"], "ok")
                self.assertEqual(apigw["rest_apis"]["status"], "unavailable")
                self.assertIn("AccessDeniedException", apigw["rest_apis"]["detail"])
                self.assertEqual([a["ApiId"] for a in apigw["http_apis"]], ["h1"])


class ReadOnlyGuaranteeTests(_TmpRunDir):
    def test_every_command_in_a_full_run_is_read_only(self) -> None:
        cli = FakeCli(gh=_github_ok(), aws=_aws_ok())
        self.assertEqual(
            self.run_main(
                cli,
                "--repo",
                REPO,
                "--aws-profile",
                "example-audit",
                "--aws-role-prefix",
                "example-gha-",
            ),
            0,
        )
        gh_calls = [c for c in cli.calls if c[0] == "gh"]
        aws_calls = [c for c in cli.calls if c[0] == "aws"]
        self.assertGreaterEqual(len(gh_calls), 8)
        self.assertGreaterEqual(len(aws_calls), 10)
        for call in gh_calls:
            with self.subTest(call=call):
                self.assertEqual(call[:4], ["gh", "api", "--method", "GET"])
                self.assertFalse(set(call[4:]) & snap.GH_FORBIDDEN_FLAGS)
                self.assertNotIn("/secrets", call[-1])
        for call in aws_calls:
            with self.subTest(call=call):
                pair = (call[7], call[8])
                self.assertIn(pair, snap.AWS_ALLOWED_OPERATIONS)
                self.assertNotIn(call[7], ("secretsmanager", "ssm"))
                self.assertNotIn("--with-decryption", call)

    def test_guards_refuse_secret_and_mutating_commands(self) -> None:
        for service, operation in (
            ("secretsmanager", "get-secret-value"),
            ("ssm", "get-parameter"),
            ("ssm", "get-parameters-by-path"),
            ("iam", "create-role"),
            ("cloudfront", "update-distribution"),
        ):
            with self.subTest(op=(service, operation)):
                with self.assertRaises(snap.ReadOnlyViolation):
                    snap.assert_read_only_aws(service, operation)
        self.assertFalse(snap.AWS_ALLOWED_OPERATIONS & snap.AWS_FORBIDDEN_OPERATIONS)
        for path in (
            f"/repos/{REPO}/actions/secrets",
            f"/repos/{REPO}/actions/secrets/NPM_TOKEN",
            f"/repos/{REPO}/environments/production/secrets?per_page=1",
            "repos/no-leading-slash",
        ):
            with self.subTest(path=path):
                with self.assertRaises(snap.ReadOnlyViolation):
                    snap.build_gh_argv(path)
        for argv in (
            ["gh", "api", "--method", "POST", f"/repos/{REPO}"],
            ["gh", "api", "--method", "GET", "-f", "x=1", f"/repos/{REPO}"],
            ["gh", "api", "--method", "GET", "--input", "body.json", f"/repos/{REPO}"],
            ["gh", "api", "--method", "GET", "--method=POST", f"/repos/{REPO}"],
            ["gh", "api", "--method", "GET", "-XPOST", f"/repos/{REPO}"],
            ["gh", "api", "--method", "GET", "-X=POST", f"/repos/{REPO}"],
            ["gh", "api", "--method", "GET", "--field=x=1", f"/repos/{REPO}"],
            ["gh", "api", "--method", "GET", "-fx=1", f"/repos/{REPO}"],
            ["gh", "api", "--method", "GET", "-Fx=1", f"/repos/{REPO}"],
            ["gh", "api", "--method", "GET", "--raw-field=x=1", f"/repos/{REPO}"],
            ["gh", "api", "--method", "GET", "--input=body.json", f"/repos/{REPO}"],
            ["gh", "api", f"/repos/{REPO}"],
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(snap.ReadOnlyViolation):
                    snap.assert_read_only_gh_argv(argv)
        with self.assertRaises(ValueError):
            snap.assert_read_only_gh_argv(["gh", "api", "--method", "GET"])

    def test_source_never_names_a_decrypting_or_secret_value_call_outside_the_denylist(
        self,
    ) -> None:
        source = (SCRIPTS_DIR / "capture_control_plane_snapshot.py").read_text(encoding="utf-8")
        self.assertNotIn("--with-decryption", source)
        self.assertEqual(source.count('"get-secret-value"'), 1)  # only in AWS_FORBIDDEN_OPERATIONS
        self.assertNotIn("/actions/secrets", source)


if __name__ == "__main__":
    unittest.main()
