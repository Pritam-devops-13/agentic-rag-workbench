# Tuning retrieval for documents

(`docs/` is gitignored; this file is local.) Built 2026-12-07, nothing run yet: see "Not verified" at the end.

## Two kinds of control, because they act at different times

| On screen | Where | Sent as | Acts on | Remembered |
|---|---|---|---|---|
| **Document splitting** > Passage length, Overlap (and the quick settings Standard / Shorter passages / Longer passages) | beside the drop zone | form fields `chunk_size`, `chunk_overlap` on `POST /rag/documents` | the files uploaded next | this browser (`documents-splitting`) |
| **Search settings** > Passages to use, Minimum match | beside Reply style | `top_k`, `min_score` on `POST /rag/query` | the next question | this browser (`documents-search-settings`) |

Both are the person's own choice (anyone who may upload, anyone who may ask). Nothing is organization-wide: an administrator-set
policy was considered and not built (see "Not built").

A choice left at its default is not sent. The server then applies its own (`RAG_CHUNK_SIZE`, `RAG_CHUNK_OVERLAP`, `RAG_TOP_K`).

## The rule between passage length and overlap

One module, `core/splitting.py`, holds it; `Settings`, the upload route, the queued job and the screen all use the same numbers
(the screen reads them from `GET /rag/retrieval-options`, it keeps no copy).

* Passage length: **200 to 4,000 characters** (about 50 to 1,000 tokens).
* Overlap: **0 to 25% of the passage length**, rounded down (`max_overlap`). Never equal to or longer than the passage.
* The server default 1,200 / 150 is 12.5%.
* The screen's overlap slider has a ceiling that moves with the length (shorten the length and the overlap is cut back to fit), so a
  person cannot build a pair the server would refuse. The server checks again anyway: 422 with the reason on upload, a permanent
  `invalid_splitting` failure for a queued job carrying a bad pair, and the API refuses to start on a bad `RAG_CHUNK_*`.
* Both fields or neither. One alone is refused (guessing the other could break the rule for something the person never chose).
* `Settings` used to require only "overlap smaller than length", which let 1,199 of 1,200 through.

Why these limits (web research, 2026-12-07; the sources recommend, none benchmarks this corpus, so tune on your own questions):

* Overlap 10 to 20% is the usual advice (LangChain chunking guide, Weaviate, Unstructured). Azure AI Search starts at 25%
  (512 tokens, 128 overlap), Vertex AI RAG Engine defaults to 25% (1,024 / 256), Cloudflare AI Search allows up to 30%. The limit
  is the highest any of them recommends; the screen advises 10 to 20% and says why above 20% hurts (near-copies compete for the
  same slots in an answer, more to store and search). Chroma's evaluation found 200 with no overlap did well, so 0 is allowed.
* Length 256 to 512 tokens is common for question answering; Azure recommends 512 (about 2,000 characters); Vertex defaults to
  1,024 tokens (about 4,000 characters).

## What happens to documents already indexed

Splitting is recorded **per version** (`tenant_document_versions.chunk_size`, `chunk_overlap`; also in the ledger's `uploaded` event
and as MLflow params). Changing the setting does not touch what is indexed.

To re-cut a document, **upload the same file again with the new setting**. The same bytes cut another way are not "unchanged": they
become a **new version with the same content fingerprint and different passages** (the version list shows "Split in 600-character
passages, 90 overlap" under each). Same bytes, same cut is still "unchanged" (nothing processed). Different name, same bytes in the
same collection is still the 409 duplicate, whatever the cut.

Versions written before this existed have no recorded cut (NULL). They were cut with the server default of the time, so the store
assumes the *current* default for them: re-uploading an old file with the default changes nothing, with another cut re-splits it.
If the server default was changed in between, that assumption is wrong for those files (nothing to do about it without the data).

`ingest_document` always records the cut it used, including the default, so every new version is known.

The folder watcher and any job without a choice use the server default.

## Search settings

* **Passages to use** (`top_k`, 1 to 20, default `RAG_TOP_K`): how many passages go to the model. More passages give the answer more to
  draw on and cost input tokens. The screen estimates the ceiling: passages x (default length / 4 characters per token). The
  estimate uses the *standard* length because a passage is never longer than the length it was cut at; documents cut shorter send less.
* **Minimum match** (`min_score`, 0 to 1, shown as 0 to 100% in steps of 5, default off): the reranker's score is the share of the
  question's words a passage contains. Passages below the floor are set aside before the model sees them (fewer input tokens); when
  none is left the route answers 404 "No passage matched at least N% of your question's words. Lower the minimum match to see weaker
  passages." and **calls no model** (a question the documents cannot answer costs nothing).
  Why it exists: the vector search always returns its nearest passages however unrelated, so without a floor an unanswerable question
  still sends the model `top_k` weak passages.
  Honest limits: it counts shared words, not meaning, so a passage that says the same thing in other words can be set aside (the screen
  says so). Default off for that reason. It applies to every passage found, the conversation's own documents and the others alike
  (`rag_focus_min_score` still decides whether an outside document may *join* a follow-up, and is not the person's setting).
* The answer says how many passages were set aside (`set_aside`, a note under the answer, kept with the saved turn so History shows it).
* The trace records `rag.min_score` and `rag.set_aside`; the run params record `min_score`.

## Not built, on purpose

* **Search breadth** (candidates per leg, now `max(top_k * 4, 20)`): pgvector's HNSW scan returns at most `hnsw.ef_search` rows
  (default 40) and nothing here sets it, so the vector leg would silently stop deepening past 40 and the control would look
  adjustable when it is not. Needs `SET LOCAL hnsw.ef_search` in the search transaction and an `EXPLAIN` on real data (this is the
  same post-filter question as in the thread-focus review). Worth doing only if measurement shows recall is the problem.
* **RRF k** (60): the standard constant; no source suggests tuning it for a corpus this size.
* **Chunking strategy** (fixed vs paragraph): ingestion always uses paragraph; the fixed strategy is the fallback for oversized blocks.
* **An organization-wide policy** set by an administrator (default cut for everyone, or narrower limits): not asked for, and the
  per-upload choice covers the need. It would be a tenant settings table and an `Action`.
* **A "re-index all" button**: would re-extract every stored original with a new cut. Re-uploading does it one file at a time
  (and only works for files the person still has). Needs the originals kept (document storage on) and a job per document.

## Cost note

Smaller passages mean more passages: more embeddings per upload (a paid call per new chunk on a real embedder; the
`HashingEmbedder` is free), more rows and vectors in PostgreSQL, a larger scan per search. The 200-character floor bounds it (a 2,000,000-character
file is at most 10,000 passages at the floor, against about 1,700 at the default).
A passage whose text is identical to one the document already had keeps its vector (`chunks_reused`); a re-cut mostly produces new
text, so expect most passages of a re-split to be embedded again.

## Files

`core/splitting.py` (rules), `core/config.py` (validator), `rag/ingestion.py` (`ingest_document(splitting=)`), `rag/tenant_store.py`
(`_unchanged`, `find_unchanged`, `index_document`), `rag/document_schema.py` (columns), `jobs/handlers/ingest.py`,
`api/document_routes.py` (form fields, `GET /rag/retrieval-options`, `min_score`, `set_aside`);
frontend `lib/retrieval-settings.ts`, `features/documents/retrieval-panels.tsx`, `documents-page.tsx`, `document-versions-page.tsx`.

Tests: `tests/unit/test_splitting.py`, `test_retrieval_controls.py`, `test_document_upload.py` (end of file), `test_thread_focus.py`
(floor with a thread), `tests/integration/test_document_versioning.py` (end of file);
frontend `lib/retrieval-settings.test.ts`, `documents-page.test.tsx` ("Tuning retrieval"), `document-versions-page.test.tsx`, `document-chat.test.ts`.

## Not verified

Nothing was run (tests are run by the user). Specifically: the migration (`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`) on a live
database, the SQL of `index_document` / rollback with the new columns, `GET /rag/retrieval-options` over HTTP with real auth, the
panels' layout in the narrow right-hand column, and whether the three quick settings (Shorter 600/90, Longer 2,400/300) are good
choices for your documents. The API image must be rebuilt for any of it to take effect.

## Sources

* LangChain, chunking: https://docs.langchain.com/oss/python/langchain/chunking
* Microsoft Learn, chunk documents (512 tokens, 25% overlap): https://learn.microsoft.com/azure/search/vector-search-how-to-chunk-documents
* Microsoft Learn, RAG chunking phase: https://learn.microsoft.com/azure/architecture/ai-ml/guide/rag/rag-chunking-phase
* Cloudflare AI Search, chunking (0 to 30% overlap): https://developers.cloudflare.com/ai-search/configuration/indexing/chunking/
* Google Cloud, fine-tune RAG transformations (1,024 / 256 default): https://cloud.google.com/vertex-ai/generative-ai/docs/rag-engine/fine-tune-rag-transformations
* Weaviate, chunking strategies: https://weaviate.io/blog/chunking-strategies-for-rag
* Unstructured, chunking best practices: https://unstructured.io/blog/chunking-for-rag-best-practices
* Pinecone, reciprocal rank fusion: https://docs.pinecone.io/guides/search/reciprocal-rank-fusion
