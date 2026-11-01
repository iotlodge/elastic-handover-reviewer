# Deployment summary - kest-shop-prod

> SYNTHETIC DEMONSTRATION RECORD - fictional engagement, not real customer data.

## Topology
6 nodes running Elastic Stack 9.4.6: dedicated master-eligible and hot data tiers,
warm tier for indices older than 7 days. Kibana deployed for operations dashboards.

## Data flows
Ingest via Elastic Agent and ingest pipelines into `products-*, search-analytics-*`.
