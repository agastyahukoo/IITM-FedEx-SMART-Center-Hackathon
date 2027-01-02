# Deployment

`compose.production.yaml` runs Tracer on one Linux host. Every container runs without root, with a read-only file system and no Linux capabilities. Only the ingress publishes a port. The services check their settings at startup and refuse to run with development passwords, plain HTTP or an unpinned model.

## Supported versions

| Part | Version |
| --- | --- |
| Host | Linux with Docker Engine and Compose v2 or later. Tested with 29.10 and 5.8 |
| PostgreSQL | 17 in the production images. The tests also run on 16 |
| Python | 3.12 or later (the images fix the version) |
| Node.js, to build the review page | 22 |
| AI model | Qwen3 8B through Ollama 0.40.25, both pinned by digest |
| Upgrades | from the previous release to this one (database revision 0009 to 0011) |

## Size

Start with 4 cores, 16 GB of memory and an encrypted disk. Each investigation of connected data keeps a snapshot of up to 50 MB, so plan the disk from the number of incidents and the [retention period](records.md). The model file takes 5.2 GB. With the model on a CPU, plan 32 GB of memory and four to seven minutes for each incident ([measurements](operations.md#with-the-model)). A graphics card should be much faster, but this release was not measured on one.

## Install

You need Docker, `openssl` and Python on the host. The examples use `/srv/tracer`.

1. Build the images, or pull them from your registry by digest.

   ```bash
   make images
   ```

2. Create the secrets, an internal certificate authority and the settings file. The command refuses a folder that already holds files.

   ```bash
   python3 tools/production_init.py /srv/tracer --host tracer.example.com
   ```

3. In `/srv/tracer/production.env`, set `STORAGE_ENCRYPTION` to `managed` or `customer_managed` (with `STORAGE_KEY_REFERENCE`). This records how the disk is encrypted. Tracer cannot encrypt or check the disk itself.
4. Replace `secrets/public.crt` and `secrets/public.key` with your organisation's certificate, and move `authority/authority.key` to offline storage.
5. Put one folder of exports per project in `/srv/tracer/sources`, or [connect sources](sources.md).
6. Start the database, create its tables and the first administrator.

   ```bash
   docker compose --env-file /srv/tracer/production.env -f compose.production.yaml run --rm migrate
   ```

7. Write the project map to `/srv/tracer/access/access.json` and [apply it](access.md#assign-projects). The API refuses to start until this is done.
8. Prepare the model. This step alone needs the internet. Set `MODEL_DIGEST` in `production.env` to the digest it prints. To run on the rules alone, set `MODEL_ENABLED=false` and leave out `--profile model` in the next step.

   ```bash
   docker compose --env-file /srv/tracer/production.env -f compose.production.yaml --profile setup run --rm model-prep
   ```

9. Start everything.

   ```bash
   docker compose --env-file /srv/tracer/production.env -f compose.production.yaml --profile model up -d --wait
   ```

10. Open the public address and sign in as `admin` with the password in `secrets/first_admin`. Change it. The file only creates the account the first time, so its password stops working.

An administrator manages accounts and sees no incidents. Reviewers get access through the project map.

## Optional parts

Add a file with another `-f` for each part you need. Use the same list in every command.

| File | Adds |
| --- | --- |
| `compose.production.sso.yaml` | OpenID Connect sign-in, SCIM and an outbound proxy for the identity provider only |
| `compose.production.sources.yaml` | source connectors and an outbound proxy for the listed source hosts only |
| `compose.production.intake.yaml` | signed alerts from PagerDuty, Slack or Teams |
| `compose.production.gpu.yaml` | an NVIDIA graphics card for the model |
| `compose.production.notify.yaml` | notifications and questions about incidents, with an outbound proxy for the listed hosts only |

## Other settings

A setting whose name starts with `TRACER_` has no line in `production.env`. Put it under its service in a compose file of your own and add that file last. For example, to accept larger exports:

```yaml
services:
  gateway:
    environment:
      TRACER_LIVE__MAX_BYTES: "100000000"
```

A secret setting also accepts a file: add `_FILE` to its name and mount the file.

## High availability

Every step of an investigation is saved in PostgreSQL before the next one starts, and no service keeps anything else that matters. So copies can be added without coordination:

```bash
docker compose --env-file /srv/tracer/production.env -f compose.production.yaml up -d --scale worker=3 --scale api=2
```

| Part | More than one copy | If a copy stops |
| --- | --- | --- |
| Worker | yes. Runs are leased, so two workers never do the same one | another takes its run over after the lease, 90 seconds by default, and resumes at the last step |
| API | yes. Sessions, sign-in limits, alerts and decisions live in the database | the ingress uses the others. People stay signed in |
| Gateway | yes, if every copy sees the same snapshot folder | reads are tried again |
| Ingress | put your own load balancer in front of two | the balancer uses the other |
| Model | optional. Point the workers to a balanced address | the rules finish the report and it says so |
| Manager and notifications | one. It only prepares models and sends notes | notes wait and go out when it is back |
| PostgreSQL | use a managed or replicated server | the services reconnect. [Measured](operations.md#measured-load) with an outage of 5 seconds |

The ingress looks up the API copies when it starts, so restart it after you change their number. This release was tested with several copies on one machine, not across hosts.

## Upgrade

1. Read the release notes and [make a backup](records.md#back-up). Check it.
2. Stop the `api`, `worker` and `gateway` services. A worker finishes or hands back its runs within 45 seconds.
3. Change the image names in `production.env`, then run `migrate` and start the services again.
4. Open one old report and run one new investigation before you let reviewers back in.

Reports are never rewritten. A newer release reads the reports of older ones.

## Roll back

A migration is not reversed in place. Restore the backup from before the upgrade into an empty database and start the previous images. Decisions made after that backup are lost, so export those reports first. `make upgrade-check` rehearses exactly this on a disposable database.
