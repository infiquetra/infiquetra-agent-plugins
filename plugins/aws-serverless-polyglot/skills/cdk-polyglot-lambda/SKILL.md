---
name: cdk-polyglot-lambda
description: Apply Infiquetra’s polyglot Lambda layout when changing cloud services. Check synthesized CloudFormation for wildcard permissions, custom runtime architecture, store encryption, and public buckets.
---

# CDK polyglot Lambda

Keep the deployment boundary in `infra/` using the TypeScript AWS Cloud Development Kit (CDK).
Put service handlers in `rust/`, built with `cargo-lambda-cdk` for ARM64 and the
`provided.al2023` runtime. Use `python/` with `uv` when a required library or tool
depends on the Python ecosystem. Keep cross-language event and payload contracts in `schemas/`.

## Check the synthesized stack

Run the repository's `cdk synth` from its infrastructure project before static
infrastructure scanning. Point scanners at the resulting CloudFormation templates.
From the target checkout root, run the installed checker on the synthesis output.

```sh
python3 .agents/skills/cdk-polyglot-lambda/scripts/check_cdk_template.py --json infra/cdk.out
```

The checker also accepts individual JSON template paths. A directory selects
`*.template.json` recursively, including nested stacks. JSON output contains a
`findings` array with template path, logical resource, rule ID, severity, and message.
Exit codes are 0 for clean templates, 1 for rule findings, and 2 for input errors.

- `IAM_WILDCARD` checks wildcard actions and whole-resource wildcards in identity policies. Scope permissions to the required actions and resources. The checker accepts conditions that require a fixed identity, account, organization, named tag value, source resource, or KMS service. It also accepts a bounded source network or a fixed `s3:prefix` with an optional trailing wildcard under `StringLike`. Conditions on transport, region, or time alone still produce findings.
- `LAMBDA_NOT_ARM64` requires exactly `["arm64"]` for custom `provided.*` runtimes. The gate skips managed runtimes, including CDK helper functions.
- `STORE_MISSING_KMS` requires Key Management Service (KMS) encryption. For DynamoDB `Table` and `GlobalTable` (including CDK `TableV2`), set `SSESpecification.SSEEnabled` to true and `SSEType` to `KMS`. Set `SSESpecification.KMSMasterKeyId` on every declared global table replica. Set `KmsMasterKeyId` on queues and topics and use `aws:kms` as the default bucket encryption algorithm.
- `S3_PUBLIC_EXPOSURE` checks public canned grants, all four bucket access block flags, and wildcard Allow principals in bucket policies. The checker recognizes fixed identity or source restrictions and bounded source networks. Conditions on transport alone still admit public callers. Review unresolved CloudFormation expressions in context.

## Justify an unavoidable IAM wildcard

Attach the reason to the logical resource that contains the statement. For example,
a permission that cannot be scoped to a resource can carry this metadata.

```json
{"Metadata":{"infiquetra_iam_allow_wildcard":{"reason":"This role only submits trace segments. The tracing action has no resource-level permissions."}}}
```

A nonblank reason string directly under `infiquetra_iam_allow_wildcard` also works.
That waiver covers the whole resource. For a narrower waiver, use the CDK Nag
rule `AwsSolutions-IAM5` with a nonblank reason and exact affected tokens.

```json
{"Metadata":{"cdk_nag":{"rules_to_suppress":[{"id":"AwsSolutions-IAM5","reason":"The tracing action has no resource-level permissions.","applies_to":["Resource::*"]}]}}}
```

Omitting `applies_to` waives this IAM rule across the resource. With a list,
the checker matches literal `Action::<action>` or `Resource::*` entries. Each
uncovered wildcard still produces a finding.
