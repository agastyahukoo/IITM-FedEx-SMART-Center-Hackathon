# Source inventory

| Source | Capability | Adapter | Status |
| --- | --- | --- | --- |
| Alerts | `alert.get` | bundle | Implemented |
| Delivery policy, maintenance windows | `policy.get` | bundle | Implemented |
| Asset catalogue | `asset.get`, `asset.list` | bundle | Implemented. `asset.list` lists the catalogue for the incident's scope and is read only when no recorded lineage feeds the alerting asset |
| Scheduler runs | `runs.list`, `runs.get` | bundle | Implemented |
| Service and attempt logs | `logs.query` | bundle | Implemented |
| Freshness samples | `metrics.query` | bundle | Implemented |
| Provider incidents, quota | `service_health.list`, `quota.get` | bundle | Implemented |
| Warehouse job diagnostics | `warehouse.job.get` | bundle | Implemented |
| Table schemas, batch manifests | `warehouse.schema.get`, `data.profile.get` | bundle | Implemented |
| Lineage and consumers | `lineage.list` | bundle | Implemented |
| Contracts | `contract.get` | bundle | Implemented |
| Deployments | `deploy.get` | bundle | Implemented |
| Repository files | `repo.file_at_revision` | bundle | Implemented (reads from the bundle's repo snapshot) |
| Revision comparison | `repo.compare` | bundle | In the catalogue, no playbook uses it, and the bundle adapter reports it as not available |
| Historical incidents | `incidents.search` | bundle (`history.json`) | Implemented. The worker also searches the `past_incidents` table, filled when a reviewer approves a diagnosis, with full-text search |
| Live Cloud Logging, BigQuery job metadata, GitHub read API | same capabilities | live adapters | Live cloud adapters are not included. The adapter interface in `tracer/gateway/adapters/base.py` is the extension point; each live adapter must be read-only and pass the same scope checks |
| Project export folder for an alert without a snapshot | all bundle capabilities, after collection | `tracer/gateway/collect.py` | Implemented: read-only copy of `live.sources` or `live.root/<project>` into a fingerprinted snapshot, converted by the importer |

A folder that is not a bundle is imported first (`tracer/ingest`): scheduler, warehouse, cloud-log and git exports, and any other table, JSON, YAML, CSV or Markdown read by what its columns mean.

Every adapter returns raw records to the gateway, which sanitises them and writes evidence. No adapter can write to a source.
