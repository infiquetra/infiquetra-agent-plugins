#!/usr/bin/env python3
"""Check local CloudFormation JSON against Infiquetra's serverless conventions."""

import argparse
import ipaddress
import json
import sys
from collections.abc import Iterator
from pathlib import Path


PUBLIC_BLOCK_FLAGS = (
    "BlockPublicAcls",
    "IgnorePublicAcls",
    "BlockPublicPolicy",
    "RestrictPublicBuckets",
)
IDENTITY_KEYS = {
    "aws:principalorgid",
    "aws:principalarn",
    "aws:sourcearn",
    "aws:sourceaccount",
    "aws:sourceowner",
    "aws:sourcevpc",
    "aws:sourcevpce",
    "aws:userid",
    "s3:dataaccesspointaccount",
    "s3:dataaccesspointarn",
}
IAM_SCOPE_KEYS = IDENTITY_KEYS | {
    "aws:principalaccount",
    "aws:resourceaccount",
    "aws:resourceorgid",
    "aws:sourceorgid",
    "aws:username",
    "kms:viaservice",
    "s3:prefix",
    "s3:resourceaccount",
}


def mapping(value):
    return value if isinstance(value, dict) else {}


def values(value):
    return value if isinstance(value, list) else [value]


def statements(document):
    return [s for s in values(mapping(document).get("Statement")) if isinstance(s, dict)]


def policy_documents(kind, props):
    if kind in ("AWS::IAM::Role", "AWS::IAM::User", "AWS::IAM::Group"):
        if kind == "AWS::IAM::Role":
            yield props.get("AssumeRolePolicyDocument")
        for policy in values(props.get("Policies")):
            yield mapping(policy).get("PolicyDocument")
    elif kind in (
        "AWS::IAM::Policy",
        "AWS::IAM::ManagedPolicy",
        "AWS::IAM::RolePolicy",
        "AWS::IAM::UserPolicy",
        "AWS::IAM::GroupPolicy",
    ):
        yield props.get("PolicyDocument")


def nonblank_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def iam_waived(metadata: dict, token: str) -> bool:
    waiver = metadata.get("infiquetra_iam_allow_wildcard")
    if nonblank_text(waiver) or nonblank_text(mapping(waiver).get("reason")):
        return True
    for rule in values(mapping(metadata.get("cdk_nag")).get("rules_to_suppress")):
        rule = mapping(rule)
        if rule.get("id") != "AwsSolutions-IAM5" or not nonblank_text(rule.get("reason")):
            continue
        if "applies_to" not in rule and "appliesTo" not in rule:
            return True
        scope = rule.get("applies_to", rule.get("appliesTo"))
        if isinstance(scope, list) and token in scope:
            return True
    return False


def wildcard_tokens(statement):
    for action in values(statement.get("Action")):
        if isinstance(action, str) and ("*" in action or "?" in action):
            yield f"Action::{action}"
    if "*" in values(statement.get("Resource")):
        yield "Resource::*"


def narrow_network(value):
    if not isinstance(value, str):
        return False
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        return False
    return network.prefixlen >= (8 if network.version == 4 else 32)


def fixed_identity(value):
    if value == {"Ref": "AWS::AccountId"}:
        return True
    return nonblank_text(value) and all(marker not in value for marker in ("*", "?", "${"))


def has_scoping_condition(condition, *, identity_policy=False):
    scope_keys = IAM_SCOPE_KEYS if identity_policy else IDENTITY_KEYS
    for operator, entries in mapping(condition).items():
        for key, value in mapping(entries).items():
            key = key.lower()
            candidates = values(value)
            if operator == "IpAddress" and key == "aws:sourceip":
                if candidates and all(map(narrow_network, candidates)):
                    return True
            if operator not in ("StringEquals", "ArnEquals", "StringLike", "ArnLike"):
                continue
            namespace, _, tag = key.partition("/")
            scoped_tag = identity_policy and tag and namespace in {
                "aws:principaltag", "aws:requesttag", "aws:resourcetag"
            }
            if key not in scope_keys and not scoped_tag:
                continue
            if identity_policy and key == "s3:prefix" and operator == "StringLike":
                # Accept a fixed prefix with an optional trailing wildcard.
                candidates = [v.removesuffix("*") if isinstance(v, str) else v for v in candidates]
            if candidates and all(map(fixed_identity, candidates)):
                return True
    return False


def has_key_id(value):
    if nonblank_text(value):
        return True
    if not isinstance(value, dict) or len(value) != 1:
        return False
    operator, argument = next(iter(value.items()))
    if operator == "Ref":
        return nonblank_text(argument) and argument != "AWS::NoValue"
    if operator == "Fn::If":
        return (
            isinstance(argument, list)
            and len(argument) == 3
            and all(has_key_id(branch) for branch in argument[1:])
        )
    return operator.startswith("Fn::") and bool(argument)


def kms_problem(kind, props):
    if kind in ("AWS::DynamoDB::Table", "AWS::DynamoDB::GlobalTable"):
        sse = mapping(props.get("SSESpecification"))
        if sse.get("SSEEnabled") is not True or sse.get("SSEType") != "KMS":
            return "Set SSESpecification.SSEEnabled to true and SSEType to KMS."
        if kind == "AWS::DynamoDB::GlobalTable":
            for index, replica in enumerate(values(props.get("Replicas", []))):
                replica_sse = mapping(mapping(replica).get("SSESpecification"))
                if not has_key_id(replica_sse.get("KMSMasterKeyId")):
                    return f"Set Replicas[{index}].SSESpecification.KMSMasterKeyId."
    elif kind in ("AWS::SQS::Queue", "AWS::SNS::Topic"):
        if not has_key_id(props.get("KmsMasterKeyId")):
            return "Set KmsMasterKeyId."
    elif kind == "AWS::S3::Bucket":
        rules = mapping(props.get("BucketEncryption")).get("ServerSideEncryptionConfiguration")
        for rule in values(rules):
            default = mapping(mapping(rule).get("ServerSideEncryptionByDefault"))
            if default.get("SSEAlgorithm") == "aws:kms":
                return None
        return "Set the default bucket encryption algorithm to aws:kms."
    return None


def inspect_resource(kind: str, props: dict, metadata: dict) -> Iterator[tuple[str, str]]:
    for document in policy_documents(kind, props):
        for index, statement in enumerate(statements(document)):
            if has_scoping_condition(statement.get("Condition"), identity_policy=True):
                continue
            for token in wildcard_tokens(statement):
                if not iam_waived(metadata, token):
                    yield "IAM_WILDCARD", f"Policy statement {index} contains unscoped {token}."

    if kind == "AWS::Lambda::Function":
        runtime = props.get("Runtime")
        if isinstance(runtime, str) and runtime.startswith("provided."):
            if props.get("Architectures") != ["arm64"]:
                yield "LAMBDA_NOT_ARM64", f"Set Architectures to [arm64] for {runtime}."

    problem = kms_problem(kind, props)
    if problem:
        yield "STORE_MISSING_KMS", problem

    if kind == "AWS::S3::Bucket":
        if props.get("AccessControl") in ("PublicRead", "PublicReadWrite", "AuthenticatedRead"):
            yield "S3_PUBLIC_EXPOSURE", "Remove the public bucket AccessControl grant."
        block = mapping(props.get("PublicAccessBlockConfiguration"))
        missing = [flag for flag in PUBLIC_BLOCK_FLAGS if block.get(flag) is not True]
        if missing:
            yield "S3_PUBLIC_EXPOSURE", "Enable public access block flags: " + ", ".join(missing)
    elif kind == "AWS::S3::BucketPolicy":
        for index, statement in enumerate(statements(props.get("PolicyDocument"))):
            principal = statement.get("Principal")
            public = "*" in values(mapping(principal).get("AWS", principal))
            if statement.get("Effect") == "Allow" and public:
                if not has_scoping_condition(statement.get("Condition")):
                    yield "S3_PUBLIC_EXPOSURE", f"Statement {index} allows a public principal."


def inspect_template(path: Path) -> Iterator[dict[str, str]]:
    if not path.is_file():
        raise ValueError("expected a readable template file")
    template = json.loads(path.read_text(encoding="utf-8"))
    resources = mapping(template).get("Resources")
    if not isinstance(resources, dict):
        raise ValueError("expected a CloudFormation template with a Resources object")
    for name, resource in resources.items():
        kind = mapping(resource).get("Type")
        if not isinstance(kind, str):
            raise ValueError(f"{name}: expected a resource with a Type")
        props = resource.get("Properties", {})
        if not isinstance(props, dict):
            raise ValueError(f"{name}: expected Properties to be an object")
        for rule, message in inspect_resource(kind, props, mapping(resource.get("Metadata"))):
            yield {
                "template": str(path),
                "rule_id": rule,
                "severity": "error",
                "resource": name,
                "message": message,
            }


def template_paths(source: Path) -> list[Path]:
    if not source.is_dir():
        return [source]

    def unreadable(error: OSError) -> None:
        raise error

    paths = sorted(
        directory / name
        for directory, _, files in source.walk(on_error=unreadable)
        for name in files
        if name.endswith(".template.json")
    )
    if not paths:
        raise ValueError("no *.template.json files in directory")
    return paths


def input_error(path, exc):
    return {
        "template": str(path),
        "rule_id": "INPUT_ERROR",
        "severity": "error",
        "resource": "",
        "message": str(exc),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print a JSON object with findings")
    parser.add_argument(
        "paths",
        type=Path,
        nargs="+",
        help="template file or directory containing *.template.json files",
    )
    args = parser.parse_args()
    findings = []
    seen = set()
    for source in args.paths:
        try:
            paths = template_paths(source)
        except (OSError, ValueError) as exc:
            findings.append(input_error(source, exc))
            continue
        for path in paths:
            try:
                resolved = path.resolve()
                if resolved in seen:
                    continue
                seen.add(resolved)
                findings.extend(inspect_template(path))
            except (OSError, ValueError, RuntimeError) as exc:
                findings.append(input_error(path, exc))
    if args.json:
        print(json.dumps({"findings": findings}, indent=2))
    else:
        for item in findings:
            print("{template} {resource} [{rule_id}] {message}".format(**item))
        if not findings:
            print("No findings.")
    if any(item["rule_id"] == "INPUT_ERROR" for item in findings):
        return 2
    return int(bool(findings))


if __name__ == "__main__":
    sys.exit(main())
