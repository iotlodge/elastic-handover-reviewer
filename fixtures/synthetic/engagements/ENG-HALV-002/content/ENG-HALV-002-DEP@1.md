# Deployment summary - halv-obs-prod

> SYNTHETIC DEMONSTRATION RECORD - fictional engagement, not real customer data.

## Topology
3 nodes running Elastic Stack 9.5.3: dedicated master-eligible and hot data tiers,
warm tier for indices older than 7 days. Kibana deployed for operations dashboards.

## Data flows
Ingest via Elastic Agent and ingest pipelines into `logs-warehouse-*, metrics-sensors-*`.
