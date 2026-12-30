# Document uploads: several files, duplicates, versions

(`docs/` is gitignored; this file is local.)

## Several files at once

The Documents screen takes up to **20 files** in one go (drop them, or choose several in the file picker). The server takes **one
file per request** on purpose: each file is its own job (progress, retry, idempotency key), is admitted or refused on its own (a
409 for a duplicate must not sink its neighbours), and one oversized file cannot hold a whole batch in a single request. So the
screen sends them **one after another** (`lib/upload-batch.ts`, `documents-page.tsx`), and every file ends with its own result.

* One file: told in the ordinary notice, as before.
* Several: a list with a row per file ("Queued", "Indexed", "Already indexed", "Failed", "Not sent") under a one-line summary
  ("4 files: 2 uploaded · 1 already indexed · 1 failed"). The words are the server's own for a refusal.
* A type that cannot be indexed is **not sent** and listed. More than 20 files are refused whole, nothing is sent.
* A refusal that every other file would meet too (403 folder closed to the person, 404 folder gone, 429 upload allowance used up)
  **stops the batch**; the rest are listed as "Not sent, because an earlier file was refused: ...". A duplicate (409), an oversized
  file (413) or an unreadable one (422) concerns that file only, so the batch goes on.
* Each queued file is followed as its own job in the progress list.

Known edge (not handled): two files in one drop with the same bytes under different names are both accepted at request time (the
first is only queued, not yet indexed). The worker refuses the second as a duplicate when it runs after the first has committed;
with several workers running at once both could be indexed, because the hash is checked, not enforced by a unique constraint.

## Duplicates

A file whose bytes (SHA-256) are already indexed is not processed again, before anything costs money (`_already_indexed` in
`api/document_routes.py`, `ingest_document` in `rag/ingestion.py`, `TenantPgVectorStore.find_unchanged` / `find_duplicate`):

* **Same name, same bytes, same splitting** is "unchanged": 200, `change: "unchanged"`, nothing queued, extracted, embedded or stored.
  The same bytes with a *different* splitting (the person chose another passage length or overlap, `docs/retrieval_tuning.md`) are a
  new version of the same content with different passages, not "unchanged".
* **Different name, same bytes, same collection** is refused with 409 naming the file it already is. Other collections are allowed
  (they have different readers, and refusing there would reveal that a file exists somewhere the person cannot read).
* Deleted documents, and discarded / withdrawn / superseded versions, do not count. Drafts and published versions do.

Why it matters for cost: the worker's time, one paid embedding call per chunk, object storage, PostgreSQL rows and vectors that
every search scans, and the duplicate passages that would be sent again to the model as input tokens.

## Versions are per file name

A document is identified by its file name (NFC-normalised, case-folded, trimmed): uploading a file with the same name and
different bytes is a **new version of the same document**, not a new document. `GET /documents/{id}/versions` lists every version
(state, who and when, size, passages, how many were reused or newly embedded), and the version screen (the clock icon on a file row)
shows them with a short **content fingerprint** (the first 8 characters of the SHA-256, the whole hash on hover), so a re-upload
under the same name is told apart by its content.

**Download.** `GET /documents/{id}/versions/{n}/file` returns that version's own original, not the latest. It exists only when the
original was kept (`original_stored`: the document storage overlay was on when it was uploaded). A row with no original says
"Original not kept" instead of showing no button. The saved name carries the version, "Fee Structure (v2).pdf", so two downloads
are not both "Fee Structure.pdf". The header is built safely for any name (a name outside Latin-1 used to make the response fail
with a 500; the real name now travels in `filename*`, UTF-8).

Tests: `frontend/src/lib/upload-batch.test.ts`, `documents-page.test.tsx` ("uploading several files"), `document-versions-page.test.tsx`,
`tests/unit/test_document_download.py`, `tests/unit/test_document_upload.py`, `tests/integration/test_document_versioning.py`.
