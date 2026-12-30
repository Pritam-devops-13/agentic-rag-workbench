# HTML design integration

Design source: `docs/AI Engineer Lab Overview.html`, six embedded screens. The bundle was decoded as reference data. Its sample users, simulated service states, example runs and scripts were not incorporated. The embedded Inter Latin font is served locally with its license under `frontend/public/fonts/`.

## Implementation plan and outcome

1. Reuse the Next.js App Router, authenticated layout, API client, notices, buttons and existing feature modules. Apply the source's forest-green navigation, neutral canvas, Inter typography, 12px cards, readable spacing and responsive layouts.
2. Use question-first Documents, compact totals and a persistent answer region. Add a conversation rail and a separate Agents route while retaining saved/shared history and permission-aware sharing.
3. Build on the pre-existing uncommitted access-map implementation. Add role inspection, permission differences and staged writes with explicit save/undo and partial-failure handling.
4. Connect supported interactions to the APIs below. Render unknown status honestly and omit controls requiring absent contracts.
5. Verify with frontend interaction/contract tests, type checking, lint and production build. No backend routes or authentication policies were weakened.

## Feature/API map

All application API paths below go through the existing same-origin `/backend` rewrite and `apiRequest`/`authenticatedFetch`. Unsafe methods retain CSRF protection. FastAPI remains authoritative for tenant isolation and authorization.

| UI feature | API or implementation | Coverage / limitations |
| --- | --- | --- |
| Sign in, session, sign out | `/auth/login`, `/auth/me`, `/auth/logout`, `/auth/csrf` | Supported; existing WorkOS flow retained. |
| Feature-gated navigation and direct routes | `/auth/me` evaluated `features` | Documents/Observability respect disabled flags; access requires `access_admin`. Agents uses existing server action authorization. |
| Overview system status / refresh | `GET /health` | Partial: MLflow is probed; gateway flag validates configuration, not reachability. Labels preserve that distinction ("Not configured", never "Unavailable"). If `/health` itself fails, tiles read "Unknown" rather than claiming an outage. |
| Recent activity / resume / open | `GET /conversations?scope=mine`, `GET /rag/documents` | Supported; open exact conversation/document routes; source failures are reported. No synthetic activity. |
| Architecture disclosure | Static application architecture | Local disclosure, no API required. |
| Document totals and search | `GET /rag/documents`, client aggregation/filter | Supported; totals reflect returned library records, not all historical blob storage. |
| Upload / drop / processing | `POST /rag/documents`, `Prefer: respond-async`, `GET /jobs` and `/jobs/{id}` | Supported; inline fallback preserved. One file per upload, explicit rejection for multiple files. |
| Cancel ingestion / retry failure | `POST /jobs/{id}/cancel`, `/jobs/{id}/replay` | Supported when jobs enabled. Retry is admin-only and may fail if the original blob expired. Returned failures are shown. |
| Document question / answer / citations | `POST /rag/query` | Supported. Displays real excerpts/page references. Each citation links to its document's version page when the API returns `document_id` (it does for indexed chunks); the original-file download stays on that page. |
| Versions / original / diff / events | `GET /rag/documents/{id}/versions`, `/events`, `/diff`, `/versions/{v}/file` | Existing version screen retained; originals depend on configured storage. |
| Publish / rollback / discard / withdraw / purge | Existing document version POST/DELETE routes | Existing permission-aware controls retained; API `can` governs access. |
| Chat suggestions / copy | Local composer fill / Clipboard API | Supported; copy failure is reported. |
| Chat send / streaming / stop | `POST /chat` SSE; AbortController | Supported. Stop aborts the browser request; it is not advertised as guaranteed cancellation of upstream generation. |
| Save / reopen / continue | `/chat` save_history/conversation_id; `GET /conversations`, `GET /conversations/{id}` | Supported; server-loaded history preserved. New chat resets session identity. |
| Mine / shared / search / pagination | `GET /conversations?scope=mine\|shared`, client search; detail `before_seq` | Supported; search covers fetched list, not a server-wide full-text index. Earlier-message loading retained. |
| Sharing with people/groups | `/conversations/{id}/members`, `/groups`, member/group DELETE endpoints | Supported; only displayed when `can.share`, continuation only when `can.write`; feature-off errors retained. |
| Run standard agent | `POST /chat/agent` | Supported; answer and returned textual trace. Saved answers accessible through conversation history. |
| New human approval run | `POST /agents/hitl/propose` | Supported; separate from standard agent execution, which does not promise approval pauses. |
| Runs list / needs approval | `GET /agents/hitl/threads?limit=200` | Partial: latest 200 caller-owned approval threads. Does not combine standard agent history into a fictitious unified run list. |
| Approval details / event history | `GET /agents/hitl/threads/{id}` | Supported; real proposed action, risk, result and event records. |
| Approve / reject / edit | `POST /agents/hitl/resume` | Supported; server owns authorization, conflicts and expiration. |
| Timeline / select checkpoint / rewind | `GET /agents/hitl/history`, `POST /agents/hitl/rewind` | Supported summary fields and replay. Expired threads omit rewind. |
| Per-node input/output, full state diff, spans, durations | Not in checkpoint summary response | Missing; no simulated steps, timings or State/Trace tabs. |
| Exact MLflow trace links | Some stored-message metadata has trace/run IDs; no complete canonical link contract | Partial; console link remains available, no guessed per-response URLs. |
| People list / role change / removal | `GET /org/members`, `PATCH/DELETE /org/members/{user_id}` | Supported; self/last-admin protections retained on server and self controls disabled in UI. |
| Roles / permissions / read-only resource roles | `GET /org/model` | Supported; Map/Matrix, search, technical labels, differences, role inspector. Conversation roles cannot be assigned here. |
| Stage role moves / save all / undo | Local staging followed by individual member PATCH calls | Partial: sequential writes, promotions first, stop on failure, clear only successes. Not an atomic transaction. Unsaved edits are listed explicitly. |
| Group create / rename / delete / membership | `/org/groups`, `/org/groups/overview`, `/org/groups/{id}`, `/org/groups/{id}/members/{user_id}` | Supported; existing group UI retained. |
| Console links | Existing local MLflow/Grafana/Alertmanager/RabbitMQ/SeaweedFS addresses | Supported for the local deployment; retained real ports instead of prototype anchors. |
| Console reachability / alert counts | `/health` for MLflow only | Partial/missing: no aggregate service probe or Alertmanager summary API. Other consoles say status not monitored; alert counts are omitted. |

## Required backend work for full prototype parity

- Add an authenticated, feature-gated operations summary with measured service status, active alert count, check timestamps and deployment-configured console URLs. Keep credentials/server-only network access in the backend.
- Return canonical trace URLs for streamed and stored replies, agent runs and checkpoint spans. `/rag/query` and `/chat/agent` already return `trace_id` (and `/rag/query` a `run_id`), but no experiment ID or MLflow base URL, which a trace link needs.
- Add authorization-checked checkpoint-detail responses containing redacted input/output/state, previous-state differences, span IDs and timings. Current checkpoint responses are summaries only.
- For transactional bulk role changes, add a bulk endpoint with concurrency protection, validation of the final administrator set and per-member audit records. Current sequential saving is deliberately explicit.
- A combined, paginated run-history contract is needed for a single exhaustive list of ordinary agent runs and HITL threads. Current UI accurately labels the approval-thread list.

## Deployment and validation

If `AUTH_RETURN_URLS` is an explicit allowlist, add the deployment's `/app/agents` URL so login from that new route can return there. Existing environment secrets and allowlists were not modified.

The live backend was unreachable from the execution sandbox. The request for an outside-sandbox localhost health check was declined, so no live WorkOS session, model generation, production mutation or authenticated browser flow was claimed as verified. Interaction tests use test-only API fixtures; shipped UI contains no mock API, seeded user, simulated success or fallback records.
