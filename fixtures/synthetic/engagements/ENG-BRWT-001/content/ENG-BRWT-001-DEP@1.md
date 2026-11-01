# Deployment summary - brwt-docs-prod

> SYNTHETIC DEMONSTRATION RECORD - fictional engagement, not real customer data.

## Topology
5 nodes running Elastic Stack 9.5.2: dedicated master-eligible and hot data tiers,
warm tier for indices older than 7 days. Kibana deployed for operations dashboards.

## Data flows
Ingest via Elastic Agent and ingest pipelines into `clinical-docs-*`.
