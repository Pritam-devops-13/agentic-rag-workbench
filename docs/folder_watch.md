# Watch folders

An administrator puts a PDF, DOCX, XLSX or PPTX into a workspace's **watch folder** in SeaweedFS and it is indexed
in the background, once, into that workspace's **watch collection**. Everyone in the workspace can then search it.

It does not add a second queue. The watcher creates the same `ingest.document` job the upload route creates, so
everything in [async_jobs.md](async_jobs.md) applies unchanged: the outbox, RabbitMQ, the workers, retries and the
dead-letter queue. Celery is not used (see the end).

## Where files go

One bucket (`documents`, see docs/document_versioning.md), two folders per workspace:

```
documents
└── workspaces/
    └── <tenant_id>/                      the organization (WorkOS org_01...)
        └── <workspace id>/               the workspace's id (administrators get the folder path with the workspace: `watch_folder`)
            ├── watch/                    administrators drop files here: they are indexed automatically
            │   ├── handbook.pdf
            │   └── .originals/<sha256>/handbook.pdf    the app's own copy of what it indexed (never scanned)
            └── uploads/
                └── <sha256>/<file name>  the original of everything uploaded on the Documents screen
```

* **Documents screen** (members, owners and administrators): the file is indexed into the collection the person
  chose, and its original is kept in that workspace's `uploads/` folder.
* **Watch folder** (administrators only): the file is indexed into the workspace's watch collection
  ("Watched files - <workspace name>", made together with the workspace). Its original is kept under
  `watch/.originals/`.
* Members and owners cannot reach the watch folder. They read what lands there through normal collection access:
  the watch collection is a collection of the workspace, so every member and owner of it (and administrators) search
  it, and nobody else does.
* How many files members and administrators uploaded in a workspace is a question for the document ledger
  (`uploaded_by_role` on every version; the watcher records `admin`), not for the folders: the folders say *how* a file
  arrived, the ledger says *who* sent it and in what role at the time.

`<tenant_id>` is the WorkOS organization id when `AUTH_ENABLED=true`, and `dev-tenant` when it is off. The tenant and the
workspace are read from the key and trusted: nobody is authenticated, so **whoever can write to the bucket chooses
the organization and the workspace**. Keep the storage keys, and the filer port, with administrators.

Anything that does not fit the layout is ignored: no tenant or workspace, sub-folders (so `.originals/` is never
scanned), the `uploads/` folder, the old `inbox/<tenant>/<file>` layout, other prefixes (`blobs/` holds the originals of
documents stored before workspaces), unsupported types, hidden files, `~$` lock files and `.part` `.tmp` `.crdownload`
`.swp` `~` leftovers. The same file name in two workspaces is one document name in the organization (see Limits).

Workspaces made before this existed have no watch collection until an administrator runs
`python scripts/move_documents_to_workspace.py --tenant <org> --ensure-watch-collections --apply` (it moves nothing; without
`--apply` it only lists them).

## Run it

It needs the storage overlay (the bucket) and the messaging overlay (the workers), so pass all five files:

```bash
docker compose -f docker/docker-compose.mlflow.yml -f docker/docker-compose.messaging.yml \
  -f docker/docker-compose.storage.yml -f docker/docker-compose.storage-messaging.yml \
  -f docker/docker-compose.folder-watch.yml --env-file .env up -d folder-watcher
```

Put a file in a watch folder through the SeaweedFS filer, which is published on loopback only
(`http://127.0.0.1:8888`, browser upload, or
`curl -F file=@handbook.pdf http://127.0.0.1:8888/buckets/documents/workspaces/<tenant_id>/<workspace id>/watch/`).
The workspace's folder path is shown to administrators (`watch_folder` on `GET /projects/{id}`). The filer has no login:
anyone on the host can write through it. Any S3 client with the app keys works too, from inside the Compose network
(the S3 port is not published).

## What it does

| Step | Rule |
|---|---|
| List | The `workspaces/` prefix (only `<tenant>/<workspace>/watch/<file>` keys count), every `FOLDER_WATCH_POLL_SECONDS` (5), all pages. |
| Settle | An object is read only after its size and last-modified time stayed the same for `FOLDER_WATCH_SETTLE_SECONDS` (10). An S3 object appears only when complete, so this is a safeguard. |
| Check | Empty or larger than `RAG_MAX_FILE_BYTES`: recorded as `rejected`, never read. |
| Read | Once. If the object was replaced or removed during the read it is left for the next pass. |
| Queue | `create_job` for the key's tenant and workspace (lane by size, job storage and the tenant's unfinished-job cap checked first, as in the upload route). |
| Busy | The tenant is at its cap, or job storage is full: stop the pass and wait the time the system names. Nothing is recorded, so the object is tried again. A 200-file drop waits instead of failing. |
| Error | Database or store error: log it, record nothing, try again on the next pass. |

The watcher never moves, renames or deletes an object. The watch folder keeps what was put there; clear it when you wish.

## When a file cannot be indexed

The job carries the workspace named by the folder, and the worker resolves its watch collection. A file that cannot go
in **fails its job at once with a message** (see the jobs list; nothing is retried, because retrying cannot fix it):

| Cause | Job error | What to do |
|---|---|---|
| The folder name is not the id of a workspace (a typo, a deleted workspace) | `workspace_not_found` | Use the workspace's id (the `watch_folder` path administrators get); move the file. |
| The workspace has no watch collection (made before this existed) | `watch_collection_missing` | Run the script above with `--ensure-watch-collections --apply`, then drop the file again. |
| The watch collection was deleted with its workspace | `collection_not_found` | The workspace is gone; nothing to do. |
| A document of that file name already lives in another collection | `collection_mismatch` | File names are unique in an organization; rename the file or move the existing document. |

The ledger already marks the object `submitted`, so after fixing the cause **change the object** (re-upload it) to
queue it again.

## Never twice: three layers

1. **Ledger** (`async_folder_seen`, migration 2; the key is its `path`): same key, size and last-modified time
   means skipped without reading the object, also after a restart. Identical bytes put again update the row and
   queue nothing.
2. **Idempotency key**: the same bytes under the same name while a job is unfinished are that job. It is the key
   the upload route uses, but it is per creating user, so an upload by a person and a drop by the watcher are two jobs.
3. **`find_unchanged`**: bytes identical to the document's current version change nothing, whatever happened to
   the ledger. This is the guarantee; the ledger only saves work.

Limits to know about:

* The same bytes under another file name (`report (1).pdf`) are a separate document. This was a decision.
* A re-upload of an object within the clock resolution of S3 (one second) with the same size is not noticed.
* Removing an object from a watch folder does nothing to the indexed document (versions can be rolled back).
* Documents queued this way are created by `folder-watcher`, with the role `admin`: they belong to that owner, so
  an administrator is needed to replace or delete them.
* The job still carries the file in PostgreSQL until the worker is done with it (the existing design), and the
  worker stores its own content-addressed original under `watch/.originals/`; the dropped object is a third copy of the
  bytes.
* A file's original stays where it was first stored. Moving a document to another workspace changes who can read it,
  not where its original is kept: the folders show where a file was first uploaded.
* File names are unique in an organization, so a file dropped in two workspaces' folders under one name is the same
  document (the second is a new version if it is in the same collection, and fails with `collection_mismatch`
  otherwise).

## Settings

`FOLDER_WATCH_PREFIX` (`workspaces/`), `FOLDER_WATCH_POLL_SECONDS`, `FOLDER_WATCH_SETTLE_SECONDS`, plus the storage keys
(`DOCUMENT_STORAGE_*`) and the job limits (`JOBS_*`, `RAG_MAX_FILE_BYTES`), which must equal the API's. Compose
pins `AUTH_ENABLED=false` for this container, as for the workers.

## Watching it

Metrics on port 9466 (Compose network only), in a registry of their own: `folder_watch_files_total{outcome}`
(submitted, rejected, deferred, unchanged), `folder_watch_pending_files`, `folder_watch_last_scan_timestamp_seconds`.
The Docker health check fails when the loop stops beating. Prometheus scrapes it, and three alerts watch it
(`FolderWatcherStalled`, `FolderWatcherBacklog`, `FolderWatcherRejectedFile`; a dead container is `ScrapeTargetDown`),
once the monitoring overlay and `docker/docker-compose.folder-watch-monitoring.yml` are added. The command and the
alert table are in [monitoring.md](monitoring.md). There is no Grafana panel for it yet.

## Verified and not verified

`tests/unit/test_folder_watcher.py` covers the key rules (tenant, workspace, `watch/` only), paging, settling,
replacement during a read, the tenant and workspace of each job, the three dedup layers, every answer of the job system,
restarts and the overlay; `tests/unit/test_workspace_watch.py` the folders of originals and how the job handler finds the
watch collection (and its two failures); `tests/integration/test_workspace_routes.py` and `test_move_documents_script.py`
the watch collection itself. **Not tested
against the real thing:** the SQL of `PostgresLedger`, a real SeaweedFS (that an object written through the filer
shows up in an S3 listing at once, and that the app identity's List and Get work on `workspaces/`), and a drop that
runs through to a finished job. Try one file by hand before relying on it.

## Why not Celery

`jobs/` and `messaging/` already provide Celery's parts: routing (lanes), reliable publishing (outbox), retries
with backoff, results (PostgreSQL), dead letters and deduplication. They acknowledge a message when a worker
*claims* the job and protect it with a database lease, so a four-hour judge run is not redelivered when RabbitMQ's
30-minute consumer timeout passes. Celery's `acks_late` would redeliver it; early acknowledgement would lose tasks
on a crash unless the lease system were rebuilt. What was missing was the trigger, which is this watcher.
