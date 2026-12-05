---
name: dynamodb-multitenant-guard
description: Apply tenant isolation and minor-data retention rules when changing DynamoDB schemas, access patterns, pagination, or write paths in shared Infiquetra services.
---

# DynamoDB multitenant guard

Model the service's access patterns in a shared table. Prefix every tenant-facing
partition key, including secondary index keys, with the authenticated tenant.
Derive that prefix on the server. A caller-supplied tenant ID cannot authorize access.

Every write needs a `ConditionExpression`. For creation, bind the tenant and
initial version on the server and require an absent key. For updates and deletes,
match the stored tenant and expected version. Increment the version atomically
on update. Apply the same guards to each write in a transaction.

Use `Query` with the tenant partition in `KeyConditionExpression` for list paths.
Continue from `LastEvaluatedKey` even when a filtered page is empty. Bind a client
cursor to the authenticated tenant and original query before accepting it.

Enforce the house retention rule `COPPA-PURGE-14D` on minor-data tables. Enable
DynamoDB time to live (TTL), set a numeric expiry from the policy's retention
event, and enforce deletion by its 14-day deadline. TTL collection is asynchronous.

Use the [multitenant patterns](references/multitenant-patterns.md) for key shapes,
conditional writes, cursors, and deadline handling.
