# Limits on an organization's use of models

(`docs/` is gitignored; this file is local.) Two people set limits, and neither can set the other's. A limit that is set is a
limit that is enforced: there is no "recorded, not yet enforced" state.

## Who sets what

| | Platform supervisor | Organization administrator |
|---|---|---|
| Where | Usage > open an organization > **Limits** | Analytics > **Budget** (needs the administrator role) |
| Monthly budget in dollars | sets it, per organization | reads it |
| Hard or soft | sets it | reads it |
| Tokens per minute | sets it | reads it |
| Models the organization may use | sets them (its own list, or follows the platform default) | reads them |
| Default models for organizations with no list of their own | **sets them** (Usage page > Default models) | - |
| Split among workspaces | reads it | **sets it** |

* **Hard** refuses requests once the month's cost reaches the budget. **Soft** never refuses: it is flagged on the supervisor's
  list ("Over 80%", "Over budget").
* **The split** is a share of the budget for each workspace, plus one share for "everything else" (personal chat and questions put
  to the whole organization's documents: they never belong to a workspace). The shares can never add up to more than the
  budget, and there must be a budget to split. A share is a **cap, not a reservation**; a workspace with no share is held only by
  the organization's budget. The organization's budget always applies, so **the lower limit blocks**. A share of 0 blocks that
  workspace. A soft budget does not make its shares hard.
* If the supervisor lowers the budget below what the administrator had split, nothing is changed for the administrator: the
  budget applies at once, both screens say the split is now over the budget, and the administrator splits it again.
* Dollars are shown to the administrator for their own organization (they cannot split a budget without them). Members never see
  money: a refusal tells them what stopped them, never an amount.

## Which models an organization gets

An organization gets, in this order: **its own list** (Limits > "Only these models"), else the **platform default** (Usage page >
Default models), else **every model** in `LLM_ENDPOINTS`. So a new customer follows the default from its first request, with
nothing set per organization. To keep a model for one customer only: add it to `LLM_ENDPOINTS` and the gateway, leave it out
of the default, and tick it in that customer's own list (a customer with its own list does not follow the default, so list
every model it should have). With no default set, every organization without a list gets every model, as before. The default
is stored in `platform_defaults` and audited like every limit (`limits_audit`, organization `platform`).

## What is enforced, and where

`api/limits_enforcement.py`, checked before any model is asked:

| Limit | Refusal | Where it is checked |
|---|---|---|
| Models | 422 for a model not allowed; 403 if no model is left | the model routes get settings narrowed to the allowed models (`model_settings_dependency`), so the picker, the defaults and the validation follow; and `clients/llm.py` refuses any other model at the one place a model is called (this also covers an agent pinned to a model the organization may not use) |
| Tokens per minute | 429 + Retry-After | Redis, a fixed one-minute window of the organization's tokens |
| Monthly budget (hard) | 429 | the month's priced cost from `usage_daily` |
| Workspace share (hard budget) | 429 | the same, for the workspace the request is in |

Covered routes: `/chat` (checked in a dependency, before the stream starts, so it is a real 429), `/chat/agent` (the workspace is
the one the named agent belongs to; the built-in agent and "auto" are in none), `/rag/query`, channel questions (the channel's
workspace) and `/prompt-lab/run`. **Not covered:** the human-in-the-loop routes, evaluation and the judge, chat titles, and
ingestion. They are small or administrator-run; add `enforce_limits` to a route when it matters.

## How exact it is

* **Rules** are cached 15 s per API process and **spend** 10 s. A change made through a process takes effect there at once and
  on the others within seconds. A budget is therefore enforced to within that much spend plus the requests already running:
  it can be overshot slightly and is not a to-the-cent cut-off.
* **Tokens per minute** is a fixed window: up to twice the limit can pass across a minute boundary, and a single request can
  overshoot by its own size.
* **Unpriced models are not counted.** A budget counts only calls with a price (`LLM_PRICING`). A model with no price is
  invisible to it (the supervisor's screen says "Incomplete"). Price every model you use.
* **Fail open, loudly.** If the limits or the spend cannot be read, the last known value is served; with none, the limit is not
  enforced for that request. It is logged (`limits: ... unavailable`) and retried after 30 s. A database hiccup does not take chat
  down. Tokens per minute is skipped when Redis is down.
* Each API process has one small pool (4 connections) shared by the ledger and the limits.

## The audit log

`limits_audit` (PostgreSQL) records every change in the same transaction as the change: who, in which role (supervisor or
admin), what, and the value before and after. One row per field that changed; saving the same values again adds nothing. A trigger
refuses UPDATE, DELETE and TRUNCATE, so the log can only grow. Both screens show the 25 newest changes; the supervisor can page
older ones (`GET /platform/organizations/{id}/limits/audit`).

## API

* Supervisor (platform session, `PlatformAction.LIMITS_READ` / `LIMITS_WRITE`):
  `GET|PUT /platform/organizations/{id}/limits`, `GET .../limits/audit`. The whole set is sent on every PUT (a field left out is
  no limit). An organization must exist (the ledger has recorded it, or WorkOS knows it), so a new customer can be given limits
  before its first request.
* Administrator (`Action.ORG_BUDGET_MANAGE`, admin role only): `GET /org/budget`, `PUT /org/budget/shares`. The organization is the
  session's; there is no route to change the budget itself.
* `GET /platform/usage` now carries each organization's budget state for the list.

## Tests

`tests/unit/test_limits_enforcement.py`, `test_limits_routes.py`, `test_limits_api.py`, `test_chat_agent_history.py`
(enforcement before any model call); `tests/integration/test_limits_store.py` (SQL, the append-only log, concurrent saves,
enforcement from real rows); frontend `features/platform/limits-panel.test.tsx`, `features/analytics/budget-panel.test.tsx`.
Unit tests get an enforcer with no limits (`limits` fixture in `tests/unit/conftest.py`), so none reads the real tables.

## The five mechanisms, and where each one lives

Read from the code and these docs, not measured on a running stack. The figures are the defaults; most are settings.

| Mechanism | What it controls | In this repo | When the limit is reached |
|---|---|---|---|
| **Rate limiting** | Requests per unit time | APISIX: 600 per minute per client IP, 1 request/s per session. API: an optional per-organization requests per minute (`TENANT_REQUESTS_PER_MINUTE`, off by default). Per model, provider figures in `LLM_GATEWAY_ENDPOINTS` (`docs/provider_limits.md`): Haiku 800 RPM, Luna 4000 RPM. | 429 with `Retry-After`. A call refused by the provider figures is not counted, so a client that keeps retrying does not hold the count up. |
| **Throttling** | The pace at which traffic is served | Only at APISIX: requests above the per-session rate (burst 3) and above `limit-conn` (4 on chat, 3 on the blocking routes) are delayed 1 s and then served. The API itself never delays a request: it admits or refuses. | Delayed first. 429 only past rate + burst, or conn + burst. |
| **Concurrency limiting** | Simultaneous operations | Four layers. APISIX `limit-conn`: one global bucket. API: 2 model requests per person (`USER_MAX_CONCURRENT_REQUESTS`); and an optional cap on all of one organization's people together (`TENANT_MAX_CONCURRENT_REQUESTS`, off by default, counted across every replica and every model route, with a per-organization override in `TENANT_QUOTAS`). The organization cap limits how much of the shared capacity one organization can hold; it does not reserve any for another. An agent stream keeps its places until the run itself ends, not until the client leaves (`docs/agent_streaming.md`); `/chat` and the blocking routes still give theirs back when the response ends. Each API process: 8 agent streams (`AGENT_STREAM_MAX_CONCURRENCY`). Job workers: one message at a time (prefetch 1). | 429 for the per-person and the per-organization cap (`Retry-After` 5 s). 503 for a full agent-stream pool (`Retry-After` 5 s). Nothing waits in a queue inside the API. |
| **Quota enforcement** | Total consumption | 100,000 tokens per person per day (`DAILY_TOKEN_BUDGET`). An optional per-organization daily token quota. A monthly dollar budget, hard or soft, with a share per workspace. Tokens per minute per organization. The models an organization may use. | 429. The daily quotas give `Retry-After` until midnight UTC. A hard budget refuses; a soft one only flags the organization on the supervisor's list. The supervisor raises the allowance. There is no automatic downgrade to a cheaper model. |
| **Backpressure** | How overload is contained and communicated | Each work queue holds at most 10,000 messages and rejects new publishes when full; the outbox keeps the row and tries again after 2 s without counting it as a failure. A tenant may have 20 unfinished jobs. Uploads waiting for a worker are capped at 512 MB. | The producer slows down and the work is kept. Callers get a refusal with `Retry-After` (30 s for the job cap, 60 s for full upload storage). |

Differences from the generic picture:

* **Rate limits and quotas are separate checks.** The per-minute figures are fixed windows (up to twice a figure can pass across a
  minute boundary). The daily and monthly figures are budgets.
* **A quota is checked before an answer exists, so it reserves.** Each running request counts as `BUDGET_RESERVE_TOKENS` (4,000)
  against the budget, so a burst cannot all pass on the same unspent balance.
* **All the limiters fail open.** With Redis down or slow a request is let through and counted
  (`limiter_fail_open_total`): a limiter must not be what takes chat down.
* **A busy or failing provider is told plainly**: the provider's own 429, a timeout or a 5xx becomes "busy" (429) or "not
  answering" (503), with no provider named (`docs/provider_limits.md`).

Known gaps:

* The APISIX `limit-count` is per gateway node; it is correct only while one gateway container runs
  (`tests/unit/test_gateway_config.py` fails otherwise).
* An agent run can be refused part-way through, because the provider check is per model call and not at admission.
* The OpenAI SDK retries a provider 429 itself; those requests are not in the provider request count.
* A provider 429 that the gateway wraps in a 5xx is read as busy only when the text says "rate limit", which has not been
  checked against a real provider response.
