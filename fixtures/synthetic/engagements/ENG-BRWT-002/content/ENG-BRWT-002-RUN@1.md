# Operational runbook - brwt-catalog-prod

> SYNTHETIC DEMONSTRATION RECORD - fictional engagement, not real customer data.

## Routine operations
Daily: check cluster health and shard allocation. Weekly: review ILM errors and disk watermarks.

## Snapshot and restore
Snapshots to the customer repository every 6 hours; restore procedure tested during acceptance.

## Incident response
Red cluster health: identify unassigned shards with the allocation explain API before any restart.

## Review
Reviewed with cust-brwt-platform on 2026-06-15.
