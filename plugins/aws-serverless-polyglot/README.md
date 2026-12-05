# AWS Serverless Polyglot

This package supplies two skills to the cloud repositories selected in the
[port descriptor](../../ports/aws-serverless-polyglot.json) for the Full tier.

- [CDK polyglot Lambda](skills/cdk-polyglot-lambda/SKILL.md) defines the service layout and runs an offline check on synthesized CloudFormation templates.
- [DynamoDB multitenant guard](skills/dynamodb-multitenant-guard/SKILL.md) covers tenant isolation, conditional writes, pagination, and retention of minor data.

From a target repository with the skills installed, inspect a synthesized assembly with Python 3.12 or later.

```sh
python3 .agents/skills/cdk-polyglot-lambda/scripts/check_cdk_template.py --json infra/cdk.out
```
