# Configuration inventory - halv-obs-prod (v2)

> SYNTHETIC DEMONSTRATION RECORD - fictional engagement, not real customer data.

## Index templates
Templates for `logs-warehouse-*, metrics-sensors-*` with explicit mappings and 1 replica.

## ILM policies
Hot 7 days, warm 30 days, delete after 180 days. Rollover at 50 GB primary shard size.

## Security
Roles `ops_read`, `ops_admin`, `ingest_writer`; API keys for ingest only.
