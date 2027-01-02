# Records and recovery

In the commands below, `tracer-ops` stands for this command. You can define it as a shell alias.

```bash
alias tracer-ops='docker compose --env-file /srv/tracer/production.env -f compose.production.yaml run --rm operations'
```

## Retention

Nothing is deleted until you set a policy for a project. Reports and snapshots have separate periods, counted from the last activity and from collection.

```bash
tracer-ops python -m tracer.ops.retention policy north-orders --packages 365 --snapshots 30 --actor alex
```

```bash
tracer-ops python -m tracer.ops.retention plan
```

```bash
tracer-ops python -m tracer.ops.retention apply --actor alex
```

`plan` shows what would go and why anything is kept. `apply` deletes it and records who did so. Questions asked about an incident and notes sent about it go with the report. Run it daily from a scheduler. Reports without a decision are kept unless the policy has `--expire-undecided`. After a snapshot expires, its reports remain readable but no new check can be run on it.

A legal hold stops deletion for a project or one incident until it is released.

```bash
tracer-ops python -m tracer.ops.retention hold north-orders --reason "case 2026-14" --actor alex
```

Only the retention role can delete records. The worker, the gateway and the API cannot. Deleted data stays in older backups until those expire, so give backups a period too.

## Back up

```bash
tracer-ops python -m tools.backup create /backups --release RELEASE
```

```bash
tracer-ops python -m tools.backup check /backups/tracer-TIME
```

One backup holds the database and the snapshots as of one moment, with digests, row counts and the retention state. It can run while Tracer works. Only the user of the containers (ID 10001) can read the files, so copy them as root to encrypted storage on another system. They contain incident evidence. Back up `production.env`, `secrets/`, the project map and both registries separately, in your secret store.

How much work you can lose equals the time between backups. Tracer does not ship continuous archiving.

## Restore

1. Install the release that made the backup, or a later one, up to and including the start of `postgres`. Do not run `migrate` first. The database and snapshot volume must be empty.
2. Restore.

   ```bash
   tracer-ops python -m tools.backup restore /backups/tracer-TIME
   ```

3. Run `migrate`. It also sets the database passwords of this installation.
4. Bring decisions made after the backup back in this order: legal holds, then `retention apply`, then disabled accounts. Otherwise deleted records return and a former member can sign in.
5. Start the services, open an old report and run one investigation.

Restoring ends all sessions. In the rehearsal on 28 December 2026 the backup took 11 seconds and the restore with a new investigation 59 seconds, for three incidents. Rehearse with your own data size before you promise a recovery time.
