# Security

## Who can reach what

| Service | Reaches | Holds |
| --- | --- | --- |
| Ingress | API | the public certificate |
| API | database, identity provider through its own proxy | session, webhook and SCIM secrets |
| Worker | database, gateway, model | its database password and the gateway token |
| Gateway | database, listed sources through their own proxy | source credentials |
| Model | nothing | nothing |

Each service signs in to PostgreSQL with its own role over verified TLS. The worker, which reads untrusted text and talks to the model, has no source credentials and no route outside. The model can only suggest checks and wording. It cannot read a source, raise a confidence grade or approve anything.

## Where data goes

| Destination | What is sent |
| --- | --- |
| Hosts in the source registry | read requests with identifiers and time windows |
| Your identity provider | the sign-in exchange |
| The hosts in `NOTIFY_DOMAINS`, only if an administrator adds a channel | a link to the report and, if chosen, its component and cause |
| A model service, only if an administrator connects one | the masked evidence and findings of each new investigation |
| Anything else | nothing |

No other address can be reached, whatever a setting or a record says: the services have no route out, and each proxy knows only its own list. The model runs inside the deployment unless an administrator connects an online service, which the production network blocks until you open a route for it. Tracer has no telemetry. Personal data and secrets are masked in the gateway before a record is stored, but the snapshots hold the original records, so protect that volume like the source systems. Masking has [known limits](../DESIGN.md#9-limits).

## Encryption

Use an encrypted disk or volume for the database, the snapshots and the backups, and record the choice in `STORAGE_ENCRYPTION`. Tracer checks only that a choice was made.

## Rotate a secret

Secrets are files in `secrets/`. Restart a service after changing one of its files.

| Secret | How to rotate it without an interruption |
| --- | --- |
| Gateway token, session secret, webhook secret, internal token | Keep the old value in the matching previous setting, for example `TRACER_GATEWAY_TOKEN_PREVIOUS` with `_FILE` added ([how to set it](deployment.md#other-settings)), start the services with both, move the senders to the new value, then remove the old one |
| Webhook and channel secrets | Also put both digests in the project map until every sender has moved. For a channel, list both files, the new one first |
| Connection key | It encrypts saved model service keys. Set the old value in `TRACER_CONNECTION_KEY_PREVIOUS`, restart, then save each service key again |
| Database passwords | Change the password file and the matching address file, run `migrate`, then restart the service. Expect a few seconds of interruption |
| Source credentials | Create the new credential in the provider, replace the file, run the smoke test, then revoke the old one |
| Identity client, SCIM and metrics tokens | Replace the file and restart the API |
| Certificates | Replace the files before they expire. Internal ones last 397 days |

Changing the session secret without its previous value signs everyone out. That is the right choice after a suspected leak.

## Check a release

```bash
make scan
```

This writes a software bill of materials, the licences and the known vulnerabilities of the locked dependencies and every image to `runs/production/scan`. It fails when a high or critical vulnerability has a released fix. CI runs it on every push.

On 28 December 2026 the scan found none in the locked dependencies or in the six images of this release. Some things remain:

- The application image contains Debian packages with high-severity reports that Debian has not fixed yet (53 on that day). None is in a Python package.
- The Ollama image is used as published and is not part of `make scan`. It had two fixable reports in the Debian packages `login` and `passwd`, which the model service does not use.
- Images and base layers are pinned by digest. The GitHub Actions in the workflows are pinned by version tag, not by commit.
- Images are not signed. Publish them to a registry you control and refer to them by digest.

Report a vulnerability as the [security policy](../../SECURITY.md) describes. Scans and tests are not a certification. Arrange an independent penetration test before connecting confidential systems.
