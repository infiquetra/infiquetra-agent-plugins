# DynamoDB multitenant patterns

## Keys and guarded writes

For a tenant's registrations, use `PK = TENANT#<tenant>` and
`SK = REGISTRATION#<registration>`. An index listing registrations by status can
use `GSI1PK = TENANT#<tenant>#STATUS#<status>` and `GSI1SK = REGISTRATION#<registration>`.
Build keys from the authenticated tenant and validated identifiers. Reject key
separators in identifier segments or encode them consistently. Store `tenantId`
and numeric `version` on the item.

| Operation | Write contract |
|---|---|
| Create | Construct keys, `tenantId`, and `version = 1` on the server. Use `PutItem` with `ConditionExpression = attribute_not_exists(PK)` to prevent replacement at the addressed key. |
| Update | Address the authenticated tenant's key. Require `#tenant = :tenant AND #v = :expected`. Use `SET #status = :newStatus, #v = #v + :one` in the same operation. |
| Delete | Use `DeleteItem` with the same tenant and version condition. Surface a conditional failure to the caller and recheck authorization and version before retrying. |

Bind `#tenant` to `tenantId`, `#v` to `version`, `:tenant` to the authenticated
tenant, and `:expected` to the version the caller read. Preserve those guards in
`TransactWriteItems`. Avoid `BatchWriteItem` on guarded paths because it cannot
carry a per-item condition.

## Query pages

For registration listings, use `KeyConditionExpression = PK = :tenantKey AND
begins_with(SK, :registration)`, binding the authenticated partition and the
literal prefix `REGISTRATION#`. A tenant filter on a table-wide `Scan` reads across
the isolation boundary. Use the same partition discipline on an index query.

Return an opaque, authenticated cursor containing the entire `LastEvaluatedKey`,
tenant, index, and original query parameters. Verify the cursor's integrity and
scope on the next request, then pass the key unchanged as `ExclusiveStartKey`.
Stop when the response omits the continuation key or returns an empty key.
An empty `Items` array alone does not signal the last page.

## COPPA-PURGE-14D

The house rule for minor data requires deletion within 14 days of the service's
documented retention trigger. Record that event's timestamp and calculate
`expiresAt = triggerEpochSeconds + 14 * 24 * 60 * 60`. Preserve the earliest
applicable deadline across retries and edits. Set `expiresAt` as a DynamoDB
Number in epoch seconds. Configure the table with
`TimeToLiveSpecification: {"AttributeName": "expiresAt", "Enabled": true}`.

Exclude expired items from reads, including direct key lookups. Schedule an
explicit tenant- and version-guarded delete in time to meet the deadline and
verify removal from the base table with a strongly consistent read. On a version
conflict, reload the item and re-evaluate the same deadline. Track failed or
overdue deletions for repair. TTL provides eventual cleanup and can lag expiry
by days. [DynamoDB time to live](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/TTL.html)
