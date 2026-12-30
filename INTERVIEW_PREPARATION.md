# Interview Preparation Progress

Repository-aware GenAI Tech Lead interview preparation. The repository is the source of truth; this file only tracks progress.

- Created: 2026-11-11 (approved by the owner)
- Repository baseline when written: commit `2cfa569`, working tree clean
- Rule: before resuming a topic, re-check that the cited files and line numbers still match (`git log -- <path>`).
- Nothing in this file has been executed unless an item is labelled TESTED or RUNTIME OBSERVED.

## Evidence labels

| Label | Meaning |
|---|---|
| VERIFIED CODE | Implementation was read |
| TEST EXISTS | A test was located, not executed |
| TESTED | The test was actually run (output seen) |
| RUNTIME OBSERVED | Behaviour was actually demonstrated |
| DOCUMENTED | Documentation only |
| INFERRED | Reasoned, not established by code |
| NOT VERIFIED | Insufficient evidence |

## Program additions requested by the owner

1. Every topic includes questions on the Docker/YAML files for that topic (compose, Dockerfiles, apisix.yaml, Prometheus/Alertmanager, GitHub Actions).
2. Every topic includes production-scale probes: the interviewer escalates one constraint at a time (replicas, 10x traffic, dependency outage, noisy tenant).
3. Question bank per topic (revised 2026-11-18, see addition 13): 3-4 open design prompts, 5-6 conceptual, 5 experience questions, 3-6 architecture variations, 3-4 operations questions, 3 scale probes.
4. Light DSA drills (added 2026-11-11): 2-3 per week, 20-30 minutes each, timed, no AI help. Patterns tied to the current topic (hash maps, heaps, sliding window, queues, concurrency primitives). Not a separate LeetCode track; stop if it turns into grinding.
5. One design prompt per topic in a domain the repository does not cover (for example a notification service), with the same one-constraint-at-a-time scale escalation. (Kept as the unfamiliar-domain prompt; the main design prompts are now GenAI-platform prompts, see addition 13.)
6. After each answer, explain it aloud in 2-3 minutes; the written version is graded.
7. Run your own tests on every challenge solution before submitting, and paste the output (the coach is read-only and cannot execute code).
8. Attempt every question cold, time-boxed, before reading any answer.
9. Decision defence (added 2026-11-12): every topic includes "why X and not Y" questions for its main design choices (for example RabbitMQ vs Kafka vs a Redis queue vs Postgres alone; RDBMS vs NoSQL vs a mix). The owner names at least two alternatives and the conditions under which each would win, plus what the current choice costs. The repository records no rationale (no ADRs; `docs/` is gitignored, W11), so the reasoning must be the owner's; the coach supplies the trade-off frame, not the answer.
10. Break-it labs (added 2026-11-12): hands-on failure experiments, one or more per topic (see "Labs and decision-defence roadmap"). Each follows the lab sheet format below. The owner runs them and pastes the output; the coach is read-only.
11. Tuning labs (added 2026-11-12): change one limit or setting at a time and record the effect on latency, 429 share, tokens and cost.
12. Challenge log (added 2026-11-12): per topic, a short problem / what we tried / what fixed it / what remains entry, confirmed by the owner. Only things the owner really lived or really fixed go in; anything found by an audit is labelled as such.
13. Architecture-first question bank (added 2026-11-18, at the owner's request). Interviewers for Senior GenAI / Tech Lead roles mostly present technology-agnostic design problems and then challenge each decision; they rarely ask about a file or line. So each topic now has: (a) 3-4 open design prompts about a GenAI platform, answered in about 30 minutes and then challenged one decision at a time; (b) conceptual questions; (c) experience questions, which are the old repository questions rephrased as "how did you handle X?" (the file is the coach's evidence, not the question, because project deep-dive rounds do probe specifics); (d) architecture variations; (e) operations questions, which are the old Docker/YAML questions made generic (health checks, secrets, rollout, what is public); (f) scale probes. Design prompts are graded on this rubric: requirements and constraints clarified; capacity estimated; algorithms chosen and justified; data model; failure modes; fairness and cost; observability; what you would measure and what you would cut.
14. Evidence cards (added 2026-11-18): per topic, one short card per design decision: what the repository does, whether it was measured, the known gap. They keep answers honest (never claim what the code does not do) and give real examples to support design answers. The coach holds them; they are not asked as questions.

## Curriculum and status

| # | Topic | Phase | Status |
|---|---|---|---|
| 1 | Rate limiting, quotas, edge protection | LEARN redone 2026-11-12; PRACTISE started 2026-11-18; closed by the owner 2026-11-27 | Closed. Owner reports the questions, design prompts, H1 and P1 complete (owner-reported; the coach saw and graded only the S1 explain-back). Outstanding: DSA-1 to DSA-3 and labs 1.1-1.3 (carried forward) |
| 2 | Docker, Compose, YAML engineering | LEARN delivered 2026-11-27; PRACTISE started 2026-11-30 | PRACTISE in progress |
| 3 | FastAPI, Pydantic, async and threadpool, SSE | - | not started |
| 4 | Redis, caching (LRU/LFU), Postgres/pgvector scaling | - | not started |
| 5 | WorkOS, RBAC, FGA, tenant isolation | - | not started |
| 6 | RAG: hybrid search, versioning, permission-aware retrieval | - | not started |
| 7 | LangGraph: checkpoints, HITL, tools, supervisor | - | not started |
| 8 | AI gateway, model routing, token economics | - | not started |
| 9 | RabbitMQ, outbox, idempotency, workers | - | not started |
| 10 | MLflow, evals, LLM-as-judge, quality gate | - | not started |
| 11 | Observability, Locust, chaos | - | not started |
| 12 | CI/CD, releases, canary | - | not started |
| 13 | Cloud, distributed systems, leadership capstone | - | not started |

## Labs and decision-defence roadmap (added 2026-11-12)

Each topic gets the labs and "why X, not Y" questions below when we reach it. Topic 1's labs are part of its PRACTISE phase. Nothing here has been run.

**Lab sheet format** (the owner fills it in; the written version is graded):
1. Hypothesis, written before the run: what will happen, and which panel, alert or number will show it.
2. Action: the exact commands.
3. Observed: pasted output or a dashboard description, with times.
4. Explanation: why it happened, and where the prediction was wrong.
5. Production change: what would be needed to survive this at real scale.

**Ground rules.** Run on the local development stack or the throwaway chaos project (`ai-lab-chaos`), never anything shared. The quality gate and any release tooling never touch live MLflow or the live stack (dry-run only). A lab marked "code change" needs the owner's explicit approval before any edit. Numbers from one laptop are for reasoning about where limits sit; they are not claims about production capacity, and the Azure production experience stays a separate story from what these labs show.

| # | Decision defence ("why X, not Y") | Labs | Code change? |
|---|---|---|---|
| 1 | Two limiter layers (APISIX `limit-*` plus the app's Redis limiter); Redis counters vs Postgres vs in-process; fixed window vs sliding window vs token bucket | 1.1 Ramp to the knee: Locust at 3, 10, 25, 50 users against the gateway; first decide the model backend (local Ollama or a paid API), predict which limit fills first, record p50/p95/time-to-first-token/429 share/in-flight per replica. 1.2 Stop `api-2` under load; watch `20-api-replicas`, `ApiReplicaDown`, the gateway 5xx ratio. 1.3 Tighten one limit at a time (tenant requests per minute, `limit-conn`, daily token budget); record 429 share, p95, tokens | No (config only). Dollar cost is tokens x price by hand until a cost counter exists; adding one needs approval |
| 2 | Compose vs Kubernetes vs Azure Container Apps; one image for both replicas; overlays vs one big file | 2.1 Stop Postgres and watch `depends_on`, healthchecks and restarts. 2.2 Unset a `${VAR:?}` secret and read the failure. 2.3 Time a rebuild after a one-line change in `src/` (W9) | Only if the layer order is changed (approval) |
| 3 | Sync `def` plus threadpool vs async end to end; SSE vs WebSocket | 3.1 Hold N streams open and time a cheap endpoint (W7, threadpool). 3.2 Pause `redis-state` and watch the limiter fail open (`LimiterFailingOpen`) | No |
| 4 | RDBMS only vs NoSQL vs a mix (the platform already uses Postgres, Redis and an object store: which workload would justify a fourth store?); pgvector vs a dedicated vector database; Redis cache vs in-process LRU | 4.1 Fill Redis to `maxmemory` and watch `RedisEvictingKeys` (W5). 4.2 Many concurrent calls vs Postgres `max_connections` (W13). Correction 2026-11-18: the usage ledger and limits store share a pool of up to 4 connections per process (`persistence/usage_ledger.py:57-63,399`); chat history, the cache, HITL, invitations, access requests and `log_usage_event` still open a connection per call (grep; not each one read). 4.3 Run the cosine check on two near-identical questions to see whether the semantic tier would match them (relevant to the remaining within-organization sharing in W6) | No |
| 5 | WorkOS vs self-built auth; app-level checks vs Postgres row-level security (W12) | 5.1 Two tenants asking a near-identical question: confirm the tenant scope blocks the cache hit (regression check on the W6 fix); then two users of one tenant, to see the remaining sharing | No (a fix needs approval) |
| 6 | Hybrid search vs vector only; permission filtering at query time vs index time | 6.1 Vary top-k and thresholds; record answer quality and latency | No |
| 7 | LangGraph vs a plain loop; Postgres checkpoints vs Redis | 7.1 Stop the API container mid agent run and resume from the checkpoint. 7.2 Time travel and human-in-the-loop expiry | No |
| 8 | Gateway vs calling providers directly; small vs large model routing; cache threshold and TTL | 8.1 Tuning lab: change model, max tokens, cache threshold; record tokens, dollars (Postgres ledger), latency, answer quality | Cost counter: yes (approval) |
| 9 | RabbitMQ vs Kafka vs a Redis queue vs Postgres alone (`SKIP LOCKED`); why an outbox; why not Celery. Expect: "the jobs already live in Postgres, why a broker?" | 9.1 Run the chaos suite (`tests/chaos`) yourself: broker restart, worker SIGKILL, relay dead; explain each invariant. 9.2 Poison message to the dead-letter queue; run `loadtests/jobs_benchmark.py` | No |
| 10 | MLflow vs alternatives for tracing and evals; limits of LLM-as-judge | 10.1 Degrade a prompt and watch the quality gate fail (throwaway MLflow only) | No |
| 11 | Prometheus/Grafana vs a managed service (Azure Monitor); how alert thresholds are chosen | 11.1 Game-day sheet: stop the API container, kill Redis, slow the model; for each, which alert fires, how fast, which panel. 11.2 Run `tests/chaos/test_monitoring_drill.py` | No |
| 12 | Canary vs blue/green vs rolling | 12.1 A canary that fails (compare `tests/integration/test_canary_gateway.py:210`); rollback. Dry-run only on the live stack | No |
| 13 | Mapping to Azure: AKS or Container Apps, Azure OpenAI, Service Bus vs RabbitMQ, Postgres Flexible Server, Azure Cache for Redis, API Management vs APISIX | 13.1 Combined game-day: 10x traffic, a lost replica, provider 429s and a budget cap at once; write the postmortem | No |

### Challenge log (owner confirms each entry; empty until then)

Format: Topic / Problem / What we tried / What fixed it / What remains / Origin (lived in the build, or found by audit).

Topic 1 candidates, to be confirmed or struck by the owner. All three were found by a code audit on 2026-11-11 and fixed on 2026-11-12, so the honest origin is "found in review", not "hit in production":
- Concurrent requests could overshoot the daily token budget (check-then-act); fixed by reserving and releasing around each request.
- The limiter's synchronous Redis client ran on the event loop with a connection per request and no timeouts; now off-loop, pooled, with timeouts and a breaker (failures are counted as `LimiterFailingOpen`).
- `/chat/agent/stream` was missing from the budgeted paths and the guard test could not notice; per the comment at `api/middleware.py:40-41` the test now finds the routes from the app itself (the test file was not re-read).

Other topics: seeded when we reach them.

## Audit findings (VERIFIED CODE unless noted; none executed)

| ID | Finding | Where |
|---|---|---|
| W1 | Budget check-then-act: pre-flight check, spend recorded after the answer | api/middleware.py:106, api/rate_limit.py:98 |
| W2 | Sync Redis client in async middleware; connection + ping per request; no socket timeouts (hang is INFERRED) | api/rate_limit.py:151-169 |
| W3 | `/chat/agent/stream` missing from `RATE_LIMITED_PATHS`; guard test and alert regex hard-code the same set. Runtime NOT VERIFIED | api/middleware.py:34, tests/unit/test_token_budget_routes.py:20 |
| W4 | limit-req key is the whole Cookie+Authorization header; limit-count policy local; limit-conn one global bucket (bypass INFERRED) | docker/apisix/apisix.yaml:105,186,196 |
| W5 | Redis holds cache and budget counters under allkeys-lru 256mb; the alert admits it | docker/docker-compose.mlflow.yml:147-154, docker/prometheus/rules/alerts.yml:641 |
| W6 | CORRECTED 2026-11-12. The tenant leak I reported earlier does not exist in the current code: `/chat` puts the tenant in both the exact-cache key and the semantic scope (`cache_owner = tenant_id or "-"`, scope `tenant\|model[\|style]`), and was fixed in commit `cae2640` (VERIFIED CODE; tests assert the tenant in the cache request: `tests/unit/test_api.py:1447,1458`, `tests/unit/test_reply_style.py:313`, TEST EXISTS, not run). What remains, narrower: the scope is the organization, not the person, so two users of one organization can still be served each other's answer to a near-identical question (HashingEmbedder, threshold 0.92; INFERRED, a deliberate organization-level sharing per the code comment, but at odds with owner-only chat privacy); and the raw question is stored in `semantic_cache.query` (VERIFIED CODE; whether it is redacted first was not checked) | api/routes.py:635-652, caching/cache.py:163-217, rag/vector_store.py:67-98 |
| W7 | Agent stream: sync generator + extra thread per stream (capacity INFERRED) | api/routes.py:1366 |
| W8 | Container hardening only on overlays; base stack has none | docker/*.yml |
| W9 | Dockerfile copies src before `uv sync`; frontend bakes env at build | docker/Dockerfile.agent:6-8, frontend/Dockerfile |
| W10 | CI: ruff F-only, compileall, compose config, unit tests; no image build/scan/deploy; actions pinned by tag | .github/workflows |
| W11 | docs/ is gitignored; 15 referenced doc paths do not exist | .gitignore:118 |
| W12 | Absent: Kubernetes/IaC, app-level LRU/LFU, Postgres RLS, bind_tools, stored load-test numbers | - |
| W13 | `log_usage_event` opens a Postgres connection and runs CREATE TABLE IF NOT EXISTS on every call | api/rate_limit.py:181-198 |

Note (2026-11-12): rows W1-W7 describe the code as audited on 2026-11-11. By the owner's notes they were fixed on 2026-11-12 (commit `cae2640`). Re-checked since in the current code: W2 (Redis is now pooled with timeouts, `api/rate_limit.py:370-389`), W3 (`/chat/agent/stream` is now in `RATE_LIMITED_PATHS`, `api/middleware.py:42`) and W6 (tenant is now in the cache key and scope; see the corrected row). W4's first claim also looks stale: the comment at `docker/apisix/apisix.yaml:205-209` says the limit-req key is now the session cookie only, not the whole Cookie header (comment read; the key line itself was not). The other rows have not been re-checked. W8-W13 are still open as far as I know.

## Topic 1: Rate limiting, quotas, edge protection

Phase log: LEARN delivered 2026-11-11 and redone 2026-11-12 against the current code. PRACTISE started 2026-11-18; closed by the owner 2026-11-27 with DSA drills and labs outstanding. No separate REVIEW was run.

Repository files studied:
- docker/apisix/apisix.yaml, docker/apisix/config.yaml
- docker/docker-compose.mlflow.yml (redis, apisix, api services; anchors)
- src/ai_engineer_lab/api/middleware.py, api/rate_limit.py, api/limits_enforcement.py
- src/ai_engineer_lab/api/dependencies.py (`budget_tracker_dependency`), core/config.py (`quota_for`)
- src/ai_engineer_lab/jobs/backoff.py (retry delay, equal jitter)
- Tests located (not executed): tests/unit/test_rate_limit.py, test_tenant_quotas.py, test_limits_enforcement.py, test_gateway_config.py, test_token_budget_routes.py; tests/integration/test_tenant_quotas_redis.py
- docker/prometheus/rules/alerts.yml (GatewayLimitsConstantlyRejecting, DailyTokenBudgetExhausted, RedisEvictingKeys)

Python/OOP concepts covered: Protocol (structural typing), frozen dataclasses as value objects, context managers and yield-dependencies, constructor dependency injection with injected clock, middleware chain, TTL cache with stale-on-error, sync I/O inside async code, wall-clock vs monotonic time.

Planned DSA drills for Topic 1 (not started): sliding-window-counter rate limiter; LRU cache (hash map + doubly linked list); token bucket with an injected clock.

### Topic 1 PRACTISE question bank (revised 2026-11-18)

Asked one at a time, cold, time-boxed; explain each answer aloud for 2-3 minutes afterwards. Questions only here; answers are never recorded in this file before the owner's attempt.

**Open design prompts (30 min each; graded on the rubric in addition 13)**
- DP1. You are designing a multi-tenant GenAI platform serving 10,000 users. The LLM provider has strict rate limits, users have different subscription plans, and some agent workflows take several minutes. Design a rate-limiting system that is scalable, fair, cost-efficient and fault-tolerant.
- DP2. Provider capacity: you use several models and several provider keys, each with its own requests-per-minute and tokens-per-minute limits, behind several replicas. Design shared admission that stays under the provider limits while using as much capacity as possible.
- DP3. Token economics: design budgets per user, team and organization (daily and monthly, in tokens and in dollars) when the output length is unknown. Cover reservations, output caps, reconciliation, and soft versus hard limits.
- DP4. Long-running agent workflows (minutes): how do limits, queues, fairness, cancellation and retries work? How do interactive and batch work share capacity?

**Conceptual**
- C1. Compare fixed window, sliding window log, sliding window counter, token bucket and leaky bucket: burst behaviour at a boundary, memory cost, and when you would pick each for an LLM API.
- C2. Why must an LLM product limit tokens and concurrency as well as request count? Which resource does each protect?
- C3. What is check-then-act in a budget check, why does it overshoot under concurrency, and what are two ways to prevent it?
- C4. When is fail-open right for a limiter and when is fail-closed right? What must you add so fail-open is safe to operate?
- C5. Why is `INCR` safe for counting while `INCRBY` followed by `EXPIRE` is not safe as a pair? What are the failure modes, and how would you make it atomic?
- C6. Output length is unknown at admission. How do you reserve budget, cap the output, and reconcile afterwards?

**Experience (about what you built)**
- E1. Walk me through what happens, end to end, when a user sends a chat request: where is each limit checked, and what is recorded when?
- E2. How did you stop concurrent requests from overshooting a user's budget, and what weaknesses remain?
- E3. What happens to in-progress requests when a client disconnects or a server crashes? How are reservations cleaned up?
- E4. How do your windows and budgets behave across replicas: clocks, day boundaries, time zones? What did you decide?
- E5. What happens when the limiter's state store is slow or down? How do you know, and what does your choice cost?

**Architecture variations**
- A1. Why enforce limits in two places, a gateway and the application? Which limits can only live in one, and why?
- A2. Redesign the model-concurrency cap for per-tenant fairness instead of one global bucket: where does it live, what state does it need, and what happens to an idle tenant's share?
- A3. Tenants are on different plans and some bring their own provider key. How does the limiter design change?
- A4. Derive the global concurrency cap from a provider quota of N tokens per minute. What inputs do you need, and how do you validate the result?
- A5. The provider returns 429 under load. Where do you retry, back off or shed, and what does the user see?
- A6. Design admission that is atomic across replicas, including recovery when a replica dies holding a reservation.

**Operations (generic; the repository's files are the coach's evidence)**
- O1. How do you configure and roll out limit changes safely: per environment, hot reload, canary, rollback?
- O2. Why would a limiter's counters live in a different datastore or instance from a cache? What eviction and persistence settings does each need?
- O3. How do health checks, startup ordering and restart policies interact when a gateway depends on application replicas? What must a health check not depend on?
- O4. In a container deployment, what do you expose publicly, what do you keep private, and how do you scrape and secure metrics and admin ports?

**Scale probes**
- S1. (asked 2026-11-18; the coach gave the answer before an attempt; the owner then wrote an explain-back, graded as a solid senior-level pass: assumptions unstated, no capacity-versus-demand comparison, missed that a gateway cap converts overload into errors, not latency) At about 25 users chatting continuously, with two replicas and a paid model API, what happens to p95 and errors, and in what order do the limits bite?
- S2. One tenant with 500 users starts a bulk operation. What happens to the other tenants? Which limit protects them, and which does not?
- S3. (asked 2026-11-18; the coach gave the answer before an attempt; re-attempt later) You add a second gateway and go to four replicas. Which limits change meaning, which stay correct, and what must change in the gateway and deployment configuration?

**Decision defence**
- D1. Why Redis for the limiter's counters, and not Postgres or in-process memory? When would each of those be the right choice?
- D2. Why a fixed window for a per-tenant requests-per-minute limit, and not a sliding window or token bucket? What would you change at 100x traffic?

**Hands-on, drills, unfamiliar domain, labs**
- H1 (30-60 min). Implement a `GlobalSlots` class with a Redis-like backend, a limit and a lease time: `acquire(token)`, `release(token)`, expired leases cleaned up, injected clock. Write your own tests, including a concurrency test, and paste the output. Build it in a scratch folder, not in the repository.
- DSA-1 sliding-window-counter limiter; DSA-2 LRU cache with O(1) get and put; DSA-3 token bucket with an injected clock (20-30 min each, timed, no AI).
- P1 (30 min). Design the rate limiting and quota system for an SMS notification service with per-customer plans, bursty campaigns and a downstream carrier with a hard cap.
- Labs 1.1 ramp to the knee (3, 10, 25, 50 users); 1.2 stop `api-2` under load; 1.3 tighten one limit at a time. See "Labs and decision-defence roadmap".

### Topic 1 evidence cards (coach reference; VERIFIED CODE unless labelled)

| Design decision | What the repository does | Measured? | Known gap |
|---|---|---|---|
| Multi-tenant fairness | Allowed models, then organization (tokens/min, monthly dollar budget, hard or soft), then workspace shares; per-user budget and concurrency; per-organization concurrent-request cap (`admit_tenant`, seen 2026-11-23); tenant-keyed counters; tenant-scoped cache | No | The gateway chat cap is still one bucket; the organization cap limits what one tenant can hold but reserves nothing for the others; tenant daily-token and requests-per-minute quotas defaulted to 0 (off) when last checked |
| Provider capacity | Organization tokens per minute in Redis (fixed window), shared across replicas. Since 2026-11-19 (seen 2026-11-23): per-endpoint provider requests-per-minute and token limits (`clients/provider_limits.py`; counters in `TokenBudgetTracker`; checked per call in `clients/llm.py`); provider 429/5xx mapped to 429/503 with `Retry-After`; a utilization-ratio metric | No | One-minute fixed windows with hand-set figures (0 = off); the check is per call, so it can refuse in the middle of an agent run; the OpenAI SDK's own retries are uncounted (documented gap, not re-verified); I have not run the tests; the gateway cap is still hand-set |
| Token economics | Reservation of an assumed 4000 tokens per running request (soft); usage recorded after the answer with an input/output split, estimates flagged; monthly dollar budget and workspace shares | No | No default output cap (`max_tokens` is sent only when an agent sets it); the dollar budget reads spend cached for about 10 s, so running requests can overshoot it (INFERRED) |
| Distributed correctness | Running requests are admitted atomically with a Redis Lua script, leased and expired after 300 s; the script reads spent usage, removes expired leases, checks concurrency and reserved-token capacity, and inserts the lease without interleaving. Idempotency and leases also exist in the jobs path (chaos tests, TEST EXISTS, not run) | Atomic admission tests added 2026-12-04; Redis-protocol integration result recorded in the change handoff | A lost client response after Redis executed the script is still ambiguous; leases bound the stale record. User and organization places are separate atomic admissions with compensating release if the second refuses; no idempotency in the chat path |
| Overload management | 429 with `Retry-After`; a short gateway delay before rejecting; RabbitMQ jobs with backoff for batch work; breakers and 30 s cool-offs for the limiter, usage ledger and limits store; fail-open policies | No | No queue for interactive chat; provider errors are classified and returned with `Retry-After` and, since commit `fab7795` (seen 2026-11-27), the model client has retries and a per-model circuit breaker (`clients/provider_health.py`, `clients/llm.py`); I have not read them in detail, so how retries are counted is NOT VERIFIED (the earlier "SDK retries uncounted" note may be out of date). Lease renewal now keeps long agent streams' reservations alive (`TokenBudgetTracker.renew`, `lease_late` metric) |
| Observability | p95 histograms and panels, limiter and quota panels, alerts, a Locust file, usage views with spend | No stored numbers (W12) | A provider utilization ratio now exists; still no cost metric in Prometheus (not re-checked) and no capacity model; no reconciliation between the Redis counters and the usage ledger |
| Financial correctness (hard budgets), checked 2026-12-04 | Token reservation uses an atomic Lua admission with a flat assumed cost (soft); monthly dollar budget and workspace shares read cached spend; unpriced calls are tracked as unknown, not zero; per-run token ceilings in agent graphs (4000 / 6000 / 2000 per worker) | Atomic admission tested; no stored production measurements | No money reservation; the ledger is a daily aggregate with an additive upsert and no per-call identity (`persistence/usage_ledger.py`), so a replayed event would double count; a failed or timed-out call records nothing; recording is best-effort and skipped during a ledger outage; no outbox; no unresolved-charge state; see the ten-factor review in the chat log |

Exercises completed (owner-reported 2026-11-27, not graded by the coach except S1): the question bank (design prompts, conceptual, experience, architecture, operations, scale probes, decision defence), hands-on H1 and unfamiliar-domain prompt P1. Outstanding: DSA-1 sliding-window counter, DSA-2 LRU cache, DSA-3 token bucket with injected clock; labs 1.1 ramp to the knee, 1.2 stop `api-2` under load, 1.3 tighten one limit at a time. S1 and S3 were answered by the coach before an attempt, so they do not count as cold attempts.
Weaknesses identified so far (from the S1 explain-back, 2026-11-18): state assumptions out loud; compare demand with capacity as numbers; remember that a cap turns overload into errors, not latency; say why API threads and Postgres connections do not bind; qualify "consistent across replicas" (soft limit, fail-open); quantify provider quota.

Open verification items (owner runs; paste output to upgrade TEST EXISTS to TESTED):
- `uv run pytest tests/unit/test_rate_limit.py tests/unit/test_tenant_quotas.py tests/unit/test_limits_enforcement.py tests/unit/test_gateway_config.py tests/unit/test_token_budget_routes.py -q --no-cov`
  (earlier notes: some tests can hang without live Redis/Postgres/MLflow when `.env` has AUTH_ENABLED=true)
- W3 runtime check: confirm whether `/chat/agent/stream` is refused for a user over the daily budget.

## Topic 2: Docker, Compose, YAML engineering

Phase log: LEARN delivered 2026-11-27 (against commit `8f60bd5`, working tree clean when read). PRACTISE started 2026-11-30. E1 and E2 were answered by the coach at the owner's request before an attempt, so they do not count as cold attempts. REVIEW pending.

Repository files studied (all read in full on 2026-11-27 unless noted):
- docker/Dockerfile.agent, docker/Dockerfile.mlflow, frontend/Dockerfile, .dockerignore
- compose.yaml (root; `include`s the main stack), docker/docker-compose.mlflow.yml (lines 1-360 plus the gateway block), docker/docker-compose.messaging.yml (head and the hardening blocks only), docker/docker-compose.monitoring.yml (read 2026-11-12)
- .github/workflows/ci.yml (full), .github/workflows/eval.yml (first 40 lines)
- Not re-read this session: the other overlays (storage, canary, folder-watch and their monitoring variants), tests/chaos compose files, `scripts/release.py`.

Findings carried in and re-checked on 2026-11-27: W8 (no container hardening in the parts of the base stack read), W9 (`COPY src/` before `uv sync`, `Dockerfile.agent` lines 6-8), W10 (CI has no image build, scan or deploy job; actions pinned by tag), plus new: base images `python:3.11-slim` and `node:22-alpine` are tags, not digests; `NEXT_PUBLIC_*` and `API_BASE_URL` are baked into the frontend image at build time; CI validates only the main stack through the root `compose.yaml` (INFERRED: overlays are not validated there).

Labs (not started): 2.1 stop Postgres and watch `depends_on`, healthchecks and restarts; 2.2 unset a `${VAR:?}` secret and read the failure; 2.3 time a rebuild after a one-line change in `src/` (W9).

### Topic 2 PRACTISE question bank (2026-11-30; files re-checked, unchanged since `8f60bd5`)

Asked one at a time, cold, time-boxed; explain each answer aloud for 2-3 minutes afterwards. Questions only; no answers are recorded here before the owner's attempt.

**Open design prompts (30 min each; rubric in addition 13)**
- DP1. You must package and deploy a multi-service GenAI platform (API replicas, a gateway, a model gateway, Postgres, Redis, a message broker, background workers, monitoring) for dev, staging and production. Design the container and deployment strategy: images, configuration, secrets, networking, startup order, health, upgrades and rollback.
- DP2. Design the CI/CD pipeline for that platform from commit to production: build, test, scan, sign, promote, deploy, canary, roll back. Where do the GenAI-specific gates (evaluations, prompt changes) go?
- DP3. Make the platform safe to run multi-tenant in containers: isolation, least privilege, secrets, resource limits, noisy neighbours, supply-chain risk.
- DP4. Design a zero-downtime upgrade for a stateful dependency: a Postgres schema migration plus a new API version, with replicas on old and new code at the same time.

**Conceptual**
- C1. Image vs container vs volume: what belongs in each, and what happens to data when a container is recreated?
- C2. Explain layer caching and how to order a Dockerfile for fast, reproducible builds. What makes a build non-reproducible?
- C3. What do multi-stage builds buy you (size, attack surface, secrets), and what do they not?
- C4. Liveness vs readiness vs startup checks: what should each depend on, and what goes wrong if liveness checks a dependency?
- C5. Build-time vs run-time configuration: explain "build once, deploy many" and how front-end public variables break it.
- C6. Why are environment variables a weak way to hold secrets, what are the alternatives, and how would you rotate one without downtime?

**Experience (about what you built)**
- E1. Walk me through what happens, in order, when you run `docker compose up` for your platform on a clean machine. What waits for what, and why?
- E2. What happens to in-flight streaming requests when an API replica stops, and what did you do about it?
- E3. How do settings reach your containers, and what surprised you?
- E4. How did you decide what is exposed on the host and what stays internal?
- E5. Which parts of your container setup are production-grade, and which would you change before production?

**Architecture variations**
- A1. Compose vs Kubernetes vs Azure Container Apps for this platform: when does each win, and what would force you to move?
- A2. One image with different commands, or separate images, for the API, workers and one-shot jobs?
- A3. Where should database migrations run (at container start, in an init job, in the pipeline)? What if two replicas start together?
- A4. Design the promotion flow so the exact image that was tested is the one deployed (tags vs digests, registry, SBOM, signing).
- A5. Redis or Postgres is down when a service starts. Should it start degraded, wait, or crash, and how does that interact with orchestrator restarts?

**Operations (generic; the repository's files are the coach's evidence)**
- O1. How do you structure deployment YAML so one definition works across environments (overlays, anchors, templating)? What are the risks of anchors and merge semantics?
- O2. Which resource settings matter for an LLM API and a worker (memory, CPU, process limits, restart policy, stop grace period), and how do you choose values?
- O3. How would you harden these containers (user, capabilities, filesystem, network) without breaking them?
- O4. What does your pipeline validate about the YAML before deployment, and what can still break at runtime?

**Scale probes**
- S1. You go from 2 to 20 API replicas on one host, then across several hosts. What breaks first in the container setup (ports, startup storms, database connections, health checks, image pulls)?
- S2. A bad image reaches production and the API crash-loops while the stateful services are healthy. Walk through detection, mitigation and rollback, and say what in your setup makes this faster or slower.
- S3. A base-image vulnerability is announced. How do you find which running containers are affected, and ship the fix to everything within a day?

**Decision defence**
- D1. Why a slim base image rather than alpine or distroless, and why the same base for the API and the workers?
- D2. Why keep Postgres, Redis and the broker in containers rather than managed services? When is each right?

**Hands-on, drills, unfamiliar domain, labs**
- H1 (30-60 min). In a scratch copy (not the repository), reorder `Dockerfile.agent` so dependency installation is cached (manifests first, then `uv sync --no-install-project`, then the source), keeping the non-root user and healthcheck. Time two builds before and after a one-line source change, and paste the output.
- DSA-1 topological sort with cycle detection (the order services start); DSA-2 earliest start time of each service given healthcheck durations (longest path in a DAG); DSA-3 a rolling-restart scheduler for N replicas with at most K unavailable (20-30 min each, timed, no AI).
- P1 (30 min). Design the build, deployment and rollback system for a multi-region ride-hailing dispatch service with weekly releases.
- Labs 2.1, 2.2, 2.3 above.

### Topic 2 evidence cards (coach reference; VERIFIED CODE from files read 2026-11-27)

| Design decision | What the repository does | Measured? | Known gap |
|---|---|---|---|
| Image build | Multi-stage, locked dependencies (`uv --frozen`), non-root user, dependency-free health endpoint | No | Dependency layer invalidated by any source change (W9); base images are floating tags |
| Configuration | Interpolation with `${VAR:-default}` and `${VAR:?}`; containers read no `.env`, every setting is named under `environment:` | No | The front-end bakes public settings at build time, so images are not promotable unchanged |
| Secrets | Required secrets fail startup if unset; provider keys go only to the one-shot `app-init` | No | Plain environment variables; no secret manager or rotation story |
| Startup and health | `depends_on` with `service_healthy` and `service_completed_successfully`; liveness checks no dependency | No | Not tested under dependency outage (lab 2.1) |
| Exposure | Only the gateway is public; data stores published on loopback only | No | Host loopback publishing is a development convenience |
| Hardening | The messaging overlay drops capabilities, is read-only, limits memory, sets stop grace periods | No | Absent from the base stack (W8) |
| CI/CD | Lint (F rules), compile, compose validation of the main stack, unit tests, front-end checks, an evaluation gate with a throwaway Postgres | No | No image build, scan, sign or deploy job; actions pinned by tag (W10); `scripts/release.py` exists but was not re-read |

Next after Topic 2 REVIEW: Topic 3, FastAPI, Pydantic, async and threadpool, SSE.
