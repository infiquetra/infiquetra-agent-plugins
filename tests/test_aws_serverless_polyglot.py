"""Exercise the installed skill's template checker and its catalog scope."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_repo  # noqa: E402
import port_config  # noqa: E402

PACKAGE = ROOT / "plugins" / "aws-serverless-polyglot"
CHECKER = PACKAGE / "skills/cdk-polyglot-lambda/scripts/check_cdk_template.py"
BLOCK_FLAGS = dict.fromkeys(
    ("BlockPublicAcls", "BlockPublicPolicy", "IgnorePublicAcls", "RestrictPublicBuckets"), True
)


def resource(kind, **properties):
    return {"Type": "AWS::" + kind, "Properties": properties}


def policy(statement):
    return resource("IAM::ManagedPolicy", PolicyDocument={"Statement": statement})


def bucket_policy(condition=None, effect="Allow"):
    statement = {"Effect": effect, "Principal": {"AWS": "*"}, "Action": "s3:GetObject"}
    if condition is not None:
        statement["Condition"] = condition
    return resource("S3::BucketPolicy", PolicyDocument={"Statement": [statement]})


class ServerlessPackTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write_stack(self, resources, name="Example.template.json"):
        path = self.directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"Resources": resources}), encoding="utf-8")
        return path

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-I", str(CHECKER), *args],
            capture_output=True,
            text=True,
            timeout=10,
        )

    def findings(self, code, *paths):
        result = self.run_cli("--json", *paths)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)["findings"]

    def test_check_cdk_template_flags_wildcard_iam_non_arm64_and_unencrypted_stores(self):
        doc = {"Statement": [{"Effect": "Allow", "Action": ["s3:*"], "Resource": ["*"]}]}
        names = {
            "Role": resource("IAM::Role", Policies=[{"PolicyDocument": doc}]),
            "Inline": resource("IAM::Policy", PolicyDocument=doc),
            "Managed": resource("IAM::ManagedPolicy", PolicyDocument=doc),
            "DefaultArch": resource("Lambda::Function", Runtime="provided.al2023"),
            "Intel": resource("Lambda::Function", Runtime="provided.al2", Architectures=["x86_64"]),
            "Table": resource("DynamoDB::Table", SSESpecification={"SSEEnabled": False}),
            "Queue": resource("SQS::Queue", SqsManagedSseEnabled=True),
            "Topic": resource("SNS::Topic"),
            "Bucket": resource("S3::Bucket", AccessControl="PublicRead"),
            "Policy": bucket_policy(),
        }
        findings = self.findings(1, self.write_stack(names))
        actual = {(f["resource"], f["rule_id"]) for f in findings}
        self.assertEqual(
            actual,
            {
                *((name, "IAM_WILDCARD") for name in ("Role", "Inline", "Managed")),
                *((name, "LAMBDA_NOT_ARM64") for name in ("DefaultArch", "Intel")),
                *((name, "STORE_MISSING_KMS") for name in ("Table", "Queue", "Topic", "Bucket")),
                ("Bucket", "S3_PUBLIC_EXPOSURE"),
                ("Policy", "S3_PUBLIC_EXPOSURE"),
            },
        )
        for f in findings:
            self.assertEqual(f["severity"], "error")
            self.assertTrue(f["message"])

    def test_check_cdk_template_passes_compliant_arm64_kms_scoped_template(self):
        key = {"Fn::GetAtt": ["ExampleKey", "Arn"]}
        scope = {"StringEquals": {"aws:SourceAccount": {"Ref": "AWS::AccountId"}}}
        self.write_stack(
            {
                "Handler": resource(
                    "Lambda::Function", Runtime="provided.al2023", Architectures=["arm64"]
                ),
                "Scoped": policy(
                    {"Effect": "Allow", "Action": "s3:*", "Resource": "*", "Condition": scope}
                ),
                "Table": resource(
                    "DynamoDB::Table", SSESpecification={"SSEEnabled": True, "SSEType": "KMS"}
                ),
                "Queue": resource("SQS::Queue", KmsMasterKeyId=key),
                "Topic": resource("SNS::Topic", KmsMasterKeyId=key),
                "Bucket": resource(
                    "S3::Bucket",
                    PublicAccessBlockConfiguration=BLOCK_FLAGS,
                    BucketEncryption={
                        "ServerSideEncryptionConfiguration": [
                            {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms"}}
                        ]
                    },
                ),
                "Policy": bucket_policy(scope),
                "NoInsecureTransport": bucket_policy(
                    {"Bool": {"aws:SecureTransport": "false"}}, "Deny"
                ),
            },
            "nested/Good.template.json",
        )
        (self.directory / "manifest.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.findings(0, self.directory), [])

    def test_global_table_requires_kms_on_table_and_every_replica(self):
        sse = {"SSEEnabled": True, "SSEType": "KMS"}
        replica = {"Region": "us-east-1", "SSESpecification": {"KMSMasterKeyId": {"Ref": "Key"}}}

        def table(**props):
            return resource("DynamoDB::GlobalTable", **props)

        stack = {
            "Missing": table(Replicas=[replica]),
            "Disabled": table(SSESpecification={**sse, "SSEEnabled": False}),
            "NoType": table(SSESpecification={"SSEEnabled": True}),
            "OtherType": table(SSESpecification={**sse, "SSEType": "AES256"}),
            "MissingReplicaKey": table(
                SSESpecification=sse, Replicas=[replica, {"Region": "us-west-2"}]
            ),
            "Encrypted": table(SSESpecification=sse, Replicas=[replica]),
        }
        findings = self.findings(1, self.write_stack(stack))
        self.assertCountEqual(
            [(f["resource"], f["rule_id"]) for f in findings],
            [(name, "STORE_MISSING_KMS") for name in stack if name != "Encrypted"],
        )

    def test_wildcard_iam_requires_a_narrowing_condition(self):
        conditions = {
            "Transport": {"Bool": {"aws:SecureTransport": "true"}},
            "Region": {"StringEquals": {"aws:RequestedRegion": "us-east-1"}},
            "Time": {"DateLessThan": {"aws:CurrentTime": "2030-01-01T00:00:00Z"}},
            "EitherPrefix": {"StringLike": {"s3:prefix": ["tenant/example/*", "*"]}},
            "OptionalTag": {"StringEqualsIfExists": {"aws:ResourceTag/Tenant": "example"}},
            "ScopedPrefix": {"StringLike": {"s3:prefix": "tenant/example/*"}},
            "ScopedTag": {"StringEquals": {"aws:ResourceTag/Tenant": "example"}},
            "ScopedService": {"StringEquals": {"kms:ViaService": "s3.us-east-1.amazonaws.com"}},
        }
        grant = {"Effect": "Allow", "Action": "*", "Resource": "*"}
        stack = {name: policy({**grant, "Condition": cond}) for name, cond in conditions.items()}
        findings = self.findings(1, self.write_stack(stack))
        unscoped = ["Transport", "Region", "Time", "EitherPrefix", "OptionalTag"]
        self.assertCountEqual(
            [(f["resource"], f["rule_id"]) for f in findings],
            [(name, "IAM_WILDCARD") for name in unscoped] * 2,  # Action and Resource
        )

    def test_check_cdk_template_honors_documented_cdk_nag_or_metadata_suppression(self):
        def nag(rule_id="AwsSolutions-IAM5", reason="Needed by example service", **fields):
            return {"cdk_nag": {"rules_to_suppress": [{"id": rule_id, "reason": reason, **fields}]}}

        metadata = {
            "House": {"infiquetra_iam_allow_wildcard": {"reason": "Needed by example service"}},
            "HouseText": {"infiquetra_iam_allow_wildcard": "Needed by example service"},
            "Nag": nag(),
            "BlankHouse": {"infiquetra_iam_allow_wildcard": {"reason": " "}},
            "BlankNag": nag(reason=" "),
            "WrongRule": nag(rule_id="AwsSolutions-IAM4"),
            "Partial": nag(applies_to=["Resource::*"]),
        }
        grant = {"Effect": "Allow", "Action": "*", "Resource": "*", "Condition": {}}
        stack = {name: {**policy(grant), "Metadata": meta} for name, meta in metadata.items()}
        findings = self.findings(1, self.write_stack(stack))
        self.assertEqual(
            {f["resource"] for f in findings}, {"BlankHouse", "BlankNag", "WrongRule", "Partial"}
        )
        partial = [f["message"] for f in findings if f["resource"] == "Partial"]
        self.assertEqual(len(partial), 1)
        self.assertIn("Action::*", partial[0])

    def test_check_cdk_template_ignores_non_custom_lambda_runtime_for_arm64_gate(self):
        path = self.write_stack(
            {
                "NodeHelper": resource("Lambda::Function", Runtime="nodejs22.x"),
                "PythonHelper": resource(
                    "Lambda::Function", Runtime="python3.12", Architectures=["x86_64"]
                ),
            }
        )
        self.assertTrue(all(f["severity"] == "info" for f in self.findings(0, path)))

    def test_public_bucket_rules_check_each_path_to_exposure(self):
        stack = {
            "Broad": bucket_policy({"StringLike": {"aws:PrincipalOrgID": "*"}}),
            "Tls": bucket_policy({"Bool": {"aws:SecureTransport": "true"}}),
            "OpenNetwork": bucket_policy({"IpAddress": {"aws:SourceIp": "0.0.0.0/0"}}),
            "BoundedNetwork": bucket_policy({"IpAddress": {"aws:SourceIp": "192.0.2.0/24"}}),
            "PublicAcl": resource(
                "S3::Bucket",
                AccessControl="PublicReadWrite",
                PublicAccessBlockConfiguration=BLOCK_FLAGS,
            ),
            "PartialBlock": resource(
                "S3::Bucket",
                PublicAccessBlockConfiguration={
                    **BLOCK_FLAGS,
                    "BlockPublicPolicy": False,
                },
            ),
        }
        findings = self.findings(1, self.write_stack(stack))
        self.assertEqual(
            {f["resource"] for f in findings if f["rule_id"] == "S3_PUBLIC_EXPOSURE"},
            {"Broad", "Tls", "OpenNetwork", "PublicAcl", "PartialBlock"},
        )

    def test_check_cdk_template_rejects_malformed_json_cleanly(self):
        broken = self.directory / "Broken.template.json"
        broken.write_text("{", encoding="utf-8")
        self.write_stack({"Later": resource("SNS::Topic")}, "nested/Later.template.json")
        missing = self.directory / "missing.json"
        findings = self.findings(2, self.directory, missing)
        self.assertEqual(
            {f["template"] for f in findings if f["rule_id"] == "INPUT_ERROR"},
            {str(broken), str(missing)},
        )
        self.assertIn(
            ("STORE_MISSING_KMS", "Later"), [(f["rule_id"], f["resource"]) for f in findings]
        )
        self.assertEqual(self.run_cli().returncode, 2)

    def test_aws_serverless_polyglot_port_descriptor_and_zero_global_chars(self):
        cfg = port_config.load(PACKAGE.name, ROOT)
        self.assertTrue(cfg.is_authored)
        self.assertEqual(cfg.installation_scope, "repo")
        self.assertEqual(set(cfg.installation_tiers), {"full"})
        self.assertEqual(len(cfg.target_repos), 32)
        self.assertEqual(
            set(cfg.assessment.skill_units),
            {"skills/cdk-polyglot-lambda", "skills/dynamodb-multitenant-guard"},
        )
        self.assertEqual(cfg.assessment.entrypoints, (str(CHECKER.relative_to(PACKAGE)),))
        self.assertFalse(cfg.explicit_only_skills)
        with (
            patch.object(check_repo, "plugin_directories", return_value=[PACKAGE]),
            patch.object(
                check_repo, "implicit_listing_size", wraps=check_repo.implicit_listing_size
            ) as measure,
        ):
            self.assertEqual(check_repo.check_skill_frontmatter(ROOT), [])
            measure.assert_called_once_with([])
        self.assertEqual(check_repo.implicit_listing_size([]), 0)
        for unit in cfg.assessment.skill_units:
            document = (PACKAGE / unit / "SKILL.md").read_text(encoding="utf-8")
            self.assertLessEqual(len(document.splitlines()), 220)
            self.assertLessEqual(len(check_repo.read_frontmatter(document)["description"]), 250)

    def test_cli_help(self):
        result = self.run_cli("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--json", result.stdout)
