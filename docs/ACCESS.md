# Read-only access

Tracer reads and never writes. This page lists the access each part needs, for the submitted setup and for a real Google Cloud project.

## In this repository

Tracer reads exported records from a folder. It holds no cloud credentials.

| Part | Can read | Can write | Enforced by |
|---|---|---|---|
| Gateway | the mounted evidence folders, read-only (`:ro`) | its own evidence store and snapshots | container mount, a closed list of read capabilities, database role `app_gateway` |
| Worker | nothing but the gateway's answers | its own findings and packages | no source mounts, database role `app_worker`, network without internet |
| API and review screen | packages and evidence | decisions, incidents and accounts | database role `app_api`, sign-in, reviewer role |
| Model | the text of a prompt | nothing | network with no route out; it gets no tools |

No part has a tool that commits, deploys, grants access or runs a query. `tests/test_safety.py` fails the build if execution or network code appears in the worker, and `tests/test_db_roles.py` checks each database role's rights.

## In a Google Cloud project

Give one service account these predefined roles, on the investigated project only. None of them can change a resource, and none can read table rows.

| Evidence | Role |
|---|---|
| Table schemas and metadata | `roles/bigquery.metadataViewer` |
| Job history (`INFORMATION_SCHEMA.JOBS`) | `roles/bigquery.resourceViewer` |
| Logs | `roles/logging.viewer` |
| Metrics and alerts | `roles/monitoring.viewer` |
| Access changes and asset history | `roles/cloudasset.viewer`, `roles/iam.securityReviewer` |
| Quotas | `roles/cloudquotas.viewer` |
| Service health | `roles/servicehealth.viewer` |
| Airflow runs | the `Viewer` role inside Airflow, with `roles/composer.user` to reach it |
| Code | a repository token with read access to contents only |

Leave out `roles/bigquery.dataViewer`, `roles/editor` and `roles/owner`. Row counts, null rates and totals come from the metrics that the platform already records.

Use short-lived credentials through service account impersonation, not a downloaded key. Check a role list before you grant it, because Google changes the contents of predefined roles.

These cloud connections are a description of the intended rights. The submitted version reads exports and was not run against a live project.
