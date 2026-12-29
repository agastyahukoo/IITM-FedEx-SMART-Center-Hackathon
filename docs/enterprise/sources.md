# Sources and alerts

Tracer can read a folder of exports or collect from connected sources. Either way it copies the records into a frozen snapshot first and investigates only that copy.

## Connect a source

1. Create a read-only identity in the provider with the permissions below.
2. Copy `config/sources.example.toml`, keep the entries you need and list only the resources Tracer may read. Each source belongs to one project and one environment.
3. Put each credential in its own file in a folder readable by the group in `SECRETS_GID`. Name those files in the registry as `/run/connectors/NAME`.
4. Set `CONNECTOR_REGISTRY`, `CONNECTOR_SECRETS_DIR` and `SOURCES_ALLOWLIST` in `production.env`, and add `compose.production.sources.yaml`.
5. Write the allowlist of the outbound proxy from the registry.

   ```bash
   uv run python -m tracer.gateway.connectors --registry sources.toml hosts --allowlist > allowlist.txt
   ```

| Provider | Reads | Smallest permission |
| --- | --- | --- |
| Airflow, Cloud Composer | listed DAGs, runs, task attempts, logs | a role that can read those DAGs, runs, tasks and logs |
| BigQuery | job metadata and table schemas, never table rows | `roles/bigquery.resourceViewer` on the project, `roles/bigquery.metadataViewer` on the datasets |
| Cloud Logging | listed logs | `roles/logging.viewer`, limited to a log view where possible |
| GitHub | listed repositories, deployments | an app with read access to contents, deployments and metadata |
| GitLab | listed repositories, deployments | `read_api`, `read_repository` |
| dbt | listed jobs, runs, manifests | a service token with Metadata Only and Job Viewer, or Read-Only |
| Databricks | listed jobs, runs, table definitions | CAN VIEW on the jobs, BROWSE on the tables |
| Snowflake | query history and schema views | a role with USAGE on the schemas and read access to the account usage views |
| PagerDuty | incidents of listed services | `incidents.read` |
| Jira | listed projects, approved runbooks | `read:jira-work` |
| ServiceNow | incidents, changes, knowledge articles of listed groups | a read-only role for those tables |

Tracer sends only fixed read requests. It refuses redirects, other hosts and plain HTTP. If a source is slow, limited or down, the report names the gap and continues with what it has.

## Check a source before relying on it

`check` validates the registry without contacting anyone. `smoke` reads one source once and prints counts, never content. Run it only with the owner's permission, first against a sandbox.

```bash
docker compose --env-file /srv/tracer/production.env -f compose.production.yaml -f compose.production.sources.yaml run --rm gateway python -m tracer.gateway.connectors smoke --source NAME --authorised
```

No connector has passed this test yet. The same test can run in CI from the manual workflow `authorised smoke test`, in a protected environment that holds the credential.

## Receive alerts

Any monitoring tool can send a signed request to `POST /api/v1/alerts`, as the [guide](../GUIDE.md#receiving-alerts) describes. For PagerDuty, Slack and Teams:

1. Copy `config/intake.example.toml` and keep the channels you need. Limit each one to its account, services or channel IDs.
2. Store the signing secret in a file and name it in the registry as `/run/intake/NAME`.
3. Set `INTAKE_REGISTRY` and `INTAKE_SECRETS_DIR`, and add `compose.production.intake.yaml`.
4. In the project map, add the digest of the secret to the project: `"intakes": {"pagerduty-orders": "SHA256-OF-THE-SECRET"}`. Apply the map.
5. Point the provider to `https://YOUR-HOST/api/v1/intake/NAME`.

For the general alert address, set `ALERT_PROJECT` to the project and add its `intake_digest`, the SHA-256 of `secrets/webhook_secret`.

An alert can only ask for an investigation. Its text is treated as untrusted, it cannot choose another project, and repeated deliveries join the same incident. Nobody can approve a report from a chat channel, and Tracer posts nothing back beyond the reply the provider's protocol requires.
