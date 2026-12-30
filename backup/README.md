# Backup and restore

Back up the data of the Docker stack, and bring it back on this machine or another one.

| File | What it does |
|---|---|
| `backup.sh` | dumps PostgreSQL, archives MLflow's artifacts volume and SeaweedFS's data volume into one dated folder |
| `restore.sh` | checks a backup, and restores it into a running stack |
| `lib.sh` | helpers both use |

Both need Docker (in WSL: Docker Desktop with WSL integration on). They find the containers and volumes by their Compose labels, so
it does not matter which overlay files you started the stack with. The project name is `ai-engineer-mlflow`; for another one, set
`COMPOSE_PROJECT_NAME` or pass `--project`.

## What is in a backup

| Data | Where it lives | In the backup |
|---|---|---|
| The app's tables and MLflow's (users, conversations, documents, agents, usage ledger, limits, audit log, MLflow traces, the gateway's encrypted keys) | PostgreSQL | **yes**: one `<database>.dump` per database, and the roles in `globals.sql` |
| MLflow run artifacts (the saved question and answer text of runs) | volume `mlflow_artifacts` | **yes**: `mlflow_artifacts.tar.gz` |
| Stored originals of uploaded documents | volume `seaweedfs_data` | **yes**, if you run the storage overlay: `seaweedfs_data.tar.gz` |
| Redis | cache, rate counters | no: it rebuilds itself |
| RabbitMQ | messages in flight | no: jobs are rows in PostgreSQL |
| Prometheus, Grafana | monitoring history | no |
| `.env` | every secret | **no**, unless you pass `--include-env` |

Also written: `manifest.txt` (when, from where, table counts) and `SHA256SUMS` (a checksum of every file).

## Back up

```bash
backup/backup.sh                 # into backup/archives/<UTC timestamp>/
backup/backup.sh --dry-run       # show what it would do, write nothing
backup/backup.sh --out /mnt/usb  # somewhere else
```

* The stack keeps running. **SeaweedFS is stopped for the few seconds** it takes to copy its files (document uploads fail
  meanwhile), because copying it live can give an inconsistent copy. `--no-stop-seaweedfs` skips that, at that risk. It is started
  again even if the backup fails.
* PostgreSQL is dumped while the app runs: each database is one consistent snapshot.
* Nothing is deleted. Old backups stay until you remove them.
* A backup that fails says so and has no `manifest.txt`, so `restore.sh` refuses it.

Then:
1. **Copy it off this machine** (another disk, another computer). A backup on the same disk is not a backup.
2. **Encrypt it for the trip.** It holds user data, conversations and the gateway's encrypted keys. `gpg -c` or `age -p` on the
   folder, or an encrypted disk.
3. **Keep `MLFLOW_CRYPTO_KEK_PASSPHRASE` safe, apart from the backup.** Without it the provider keys in the dump cannot be read.
   (That is why `.env` is not included by default: a backup with its own key beside it protects nothing.)
4. Test it now and then: `backup/restore.sh --from <folder> --check`.

Run it on a schedule, for example every night (`crontab -e`):

```
15 2 * * *  cd /home/you/mlflow-langgraph && backup/backup.sh --out /mnt/backups >> /mnt/backups/backup.log 2>&1
```

## Check a backup (changes nothing)

```bash
backup/restore.sh --from backup/archives/20261105T101035Z --check
```

It verifies every checksum, that each dump can be read by `pg_restore`, and that each archive is a valid tar.

## Restore

**This replaces data.** Each database in the backup is dropped and created again, and each volume is filled from its archive.

On the target (a new machine, or an empty stack here):

1. Put the **same `MLFLOW_CRYPTO_KEK_PASSPHRASE`** in `.env` as on the machine the backup came from.
2. Start the stack once, with the overlays you use, so Compose creates the database and the volumes:
   `docker compose -f docker/docker-compose.mlflow.yml [-f docker/docker-compose.storage.yml ...] --env-file .env up -d`
3. Restore:
   ```bash
   backup/restore.sh --from /path/to/20261105T101035Z
   ```
   It lists what it will replace and asks you to type the project name. It stops the application containers (PostgreSQL stays up),
   restores, then starts MLflow and Redis, then the rest. `--yes` skips the question.
4. On a **new address**, register `WORKOS_REDIRECT_URI` in the WorkOS dashboard and set `AUTH_API_URL`, `AUTH_RETURN_URLS` and
   `WORKOS_REDIRECT_URI` to match (they must share one hostname).
5. Check it: sign in, open an old conversation, open Usage as the supervisor, ask a question on each model.

Options: `--only postgres | mlflow-artifacts | seaweedfs`, `--project NAME`, `--force-volumes` (wipe a volume that already holds
files; without it such a volume is refused, before anything is stopped).

If a step fails, the application containers are **left stopped on purpose**, so nothing runs against a half-restored database. Fix
the cause and run the restore again (it starts over: the databases are dropped and rebuilt).

## Things to know

* The roles in `globals.sql` are kept for reference, not restored: the target's own database user (from its `.env`) owns everything.
* The restore compares each database's table count with the backup's. It does not compare rows.
* Documents' stored originals are in SeaweedFS; their text and versions are in PostgreSQL. Restore both, or a document may show without
  its original.
* A restore into an organization-heavy WorkOS environment is safe: users, organizations and roles live in WorkOS, not here. But the
  workspaces' permissions in WorkOS refer to workspace ids in the database, so restore the database together with the same WorkOS
  environment, not into a different one.
* How it was tested: the scripts were run against a stand-in `docker` command (every path: success, a failed SeaweedFS copy, a damaged
  backup, a table-count mismatch, a failed `pg_restore`, refusing a volume that holds files). They have **not** been run against real
  Docker yet. Do a first backup and a `--check`, and a restore into a throwaway project, before you depend on them.
