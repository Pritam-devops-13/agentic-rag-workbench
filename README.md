# Agentic RAG Workflows: MLflow + LangGraph

An authenticated local AI engineering workbench for running LangGraph agents, evaluating prompts and model responses, and querying versioned organization documents. Host-based Ollama provides inference while Docker Compose runs the UI, API gateway, FastAPI replicas, MLflow, PostgreSQL with pgvector, and Redis.

The repository targets local development. Optional overlays add background workers, original-file storage, and monitoring. It is not a production deployment template.

> [!CAUTION]
> The Git history contains a previously committed database backup with user/session records, encrypted gateway secrets, and traces. Do not publish this history until the remediation described in [Security](SECURITY.md) is complete. The file is removed from the current tree; history was not rewritten.

## Features

- Responsive Next.js workspace with WorkOS sign-in, streaming chat, and document RAG
- Streaming chat and multiple LangGraph agent workflows
- Dynamic, allowlisted model routing through the MLflow AI Gateway
- MLflow experiments, traces, evaluations, costs, artifacts, and organization workspaces
- WorkOS AuthKit login with PKCE, organization membership, local role policy, revocable sessions, and CSRF checks
- PDF, DOCX, XLSX, and PPTX ingestion with versions, hybrid pgvector/full-text retrieval, citations, rollback, and as-of queries
- Saved conversations, usage records, budgets, tenant quotas, deterministic guardrails, and human approval/replay workflows
- Optional RabbitMQ workers with a PostgreSQL outbox, leases, retries, cancellation, and dead letters
- Optional SeaweedFS originals, Prometheus/Grafana monitoring, quality gates, load tests, and canary releases

The default RAG embedder is a deterministic 128-dimensional hashing implementation. It demonstrates the storage and retrieval path without another model, but it is not equivalent to a semantic embedding model.

## Technology stack

| Technology | Purpose | Location |
| --- | --- | --- |
| Ollama | Local chat inference (`llama3.2:1b` by default) | Host |
| Next.js 16 / React 19 | Responsive authenticated web application | Docker |
| Node.js 22 | Frontend build and server runtime | Docker |
| APISIX | Public application entry point, balancing, and route limits | Docker |
| FastAPI | HTTP/SSE APIs, policy enforcement, and dependency composition | Docker, two replicas |
| LangGraph | Agent orchestration, checkpoints, and approval replay | Application process |
| MLflow 3.16 | Tracking, traces, workspaces, artifacts, and model gateway | Docker |
| PostgreSQL 16 + pgvector | Application records, vectors, checkpoints, and MLflow metadata | Docker |
| Redis 7.4 | Exact cache, budgets, quotas, and rate counters | Docker |
| WorkOS AuthKit | Identity and organization membership | External service |
| RabbitMQ | Optional worker wake-up/delivery layer | Optional Docker overlay |
| SeaweedFS | Optional original document storage | Optional Docker overlay |
| Prometheus/Grafana | Optional metrics, dashboards, and alerts | Optional Docker overlay |

Runtime images use Python 3.11. Source development supports Python 3.11–3.13. Dependencies are resolved in `uv.lock`; `pyproject.toml` is authoritative.

## High-level architecture

The base stack is what `docker compose up` starts.

```mermaid
flowchart TB
    Browser["Browser"]
    UI["Next.js UI :3000"]
    Edge["APISIX :8000"]
    WorkOS["WorkOS AuthKit<br/>identity and permissions"]
    API["FastAPI<br/>api and api-2"]
    Agents["LangGraph agents<br/>inside the API"]
    MLflow["MLflow :5000<br/>AI Gateway, traces, prompts"]
    Models["Model providers<br/>Ollama (default) or hosted"]
    Cache[("Redis<br/>response cache")]
    State[("Redis<br/>budgets and quotas")]
    PG[("PostgreSQL + pgvector")]

    Browser -->|pages| UI
    UI -->|"/backend/*"| Edge
    Browser -->|sign-in, callback| Edge
    Browser -->|login page| WorkOS
    Edge --> API
    API -->|sessions, permissions| WorkOS
    API --> Agents
    API -->|chat, traces, prompts| MLflow
    Agents -->|model calls| MLflow
    MLflow --> Models
    API --> Cache
    API --> State
    API --> PG
    MLflow --> PG
```

- **Requests.** The Next.js server proxies same-origin `/backend/*` requests to APISIX, which balances the two API replicas. Sign-in goes to APISIX on `:8000` directly, where the WorkOS callback lands. The browser holds only an opaque HttpOnly session cookie; WorkOS credentials stay server-side.
- **Models.** Model calls, including web search, go through MLflow's AI Gateway. `LLM_GATEWAY_ENDPOINTS` lists the providers; left blank, the gateway uses Ollama on the host through `host.docker.internal`. Provider API keys are given only to the one-shot `app-init` container, which registers the endpoints. Embeddings are computed in-process and call no provider. See [LLM gateway](docs/llm_gateway.md).
- **State.** PostgreSQL is the system of record, including documents and vectors, conversations, sessions, checkpoints and MLflow metadata. The two Redis instances differ on purpose: the response cache may evict keys when full, while the one holding budgets and quotas never does.

### Optional overlays

Overlay files in `docker/` add background jobs, original-file storage, folder watching and monitoring. The first three fit together like this:

```mermaid
flowchart TB
    API["FastAPI"]
    Watcher["Folder watcher"]
    S3[("SeaweedFS<br/>originals, watch folders")]
    PG[("PostgreSQL<br/>jobs, outbox, chunks")]
    Relay["Job relay"]
    MQ["RabbitMQ"]
    Workers["Workers<br/>ingestion, evaluation"]
    MLflow["MLflow"]

    API -->|originals| S3
    S3 -->|new files| Watcher
    API -->|queued job| PG
    Watcher -->|queued job| PG
    PG -->|outbox rows| Relay
    Relay -->|publish| MQ
    MQ -->|deliver| Workers
    Workers <-->|job file, results| PG
    Workers -->|originals| S3
    Workers -->|runs, model calls| MLflow
```

Without background jobs, the API indexes a file during the upload request. With them, an upload from the Documents screen is saved in PostgreSQL with an outbox row, the job relay publishes it to RabbitMQ, and a worker indexes it. PostgreSQL remains the record of every job.

| Overlay | Compose files in `docker/` | Adds |
| --- | --- | --- |
| Background jobs | `docker-compose.messaging.yml` | Job relay, RabbitMQ, ingestion and evaluation workers |
| Original files | `docker-compose.storage.yml`, plus `docker-compose.storage-messaging.yml` with background jobs | SeaweedFS |
| [Folder watch](docs/folder_watch.md) | `docker-compose.folder-watch.yml` (needs both rows above) | Folder watcher |
| Monitoring | `docker-compose.monitoring.yml`, plus the `*-monitoring.yml` file for jobs or folder watch | Prometheus, Grafana, Alertmanager and exporters |

Prometheus scrapes APISIX, both API replicas and exporters for PostgreSQL and Redis, and probes MLflow. Sentry is an external service used only when configured, and is not shown.

## Prerequisites

- Git
- Docker Desktop with Linux containers and Docker Compose 2.20.3+, or Linux Docker Engine with the Compose plugin
- Ollama installed and running on the host
- A WorkOS development environment with an AuthKit application and organization
- Enough disk/RAM for Docker images and the selected model; GPU acceleration is optional
- Python 3.11–3.13 and uv 0.11.9 only for source development outside Docker

Windows should use Docker Desktop with WSL2. macOS and Windows commands are included, but the primary validation environment is Linux.

## Quick start

```bash
git clone <repository-url>
cd <repository-name>
cp .env.example .env
ollama pull llama3.2:1b
docker run --rm --mount "type=bind,source=${PWD},target=/workspace" -w /workspace python:3.11-slim python scripts/configure_local.py
# Add WORKOS_API_KEY and WORKOS_CLIENT_ID to .env.
# Register http://localhost:8000/auth/callback in WorkOS.
docker compose up --build -d
docker compose exec api python -m ai_engineer_lab.services.doctor --llm
```

PowerShell uses `Copy-Item .env.example .env`; `${PWD}` works in both the Bash and PowerShell Docker command above. The host-Python alternative is in [Local setup](docs/SETUP.md#generate-local-configuration).

Open <http://localhost:3000>, sign in, and run a chat. API docs are at <http://localhost:8000/docs> after authentication; MLflow is at <http://localhost:5000>.

Compose waits for PostgreSQL, Redis, and MLflow; a one-shot initializer creates application schemas and the default model gateway endpoint; the API replicas and UI start only after initialization succeeds. Verify `app-init` shows `Exited (0)` with `docker compose ps -a`.

## Detailed installation

1. Clone or fork the repository and copy `.env.example` to `.env`.
2. Install and start Docker Desktop and host Ollama.
3. Run `ollama pull llama3.2:1b`. Only this chat model is required by default.
4. Run the Docker-based setup helper from Quick Start, or `python scripts/configure_local.py` when host Python is available, to generate missing local secrets.
5. In WorkOS, create/select an AuthKit application, register `http://localhost:8000/auth/callback`, create an organization, and add a verified user with an `admin` or `member` role.
6. Put `WORKOS_API_KEY` and `WORKOS_CLIENT_ID` in `.env`. Optionally restrict login with `WORKOS_ORGANIZATION_ID`.
7. Run `docker compose config -q` and `docker compose up --build -d`.
8. Check `docker compose ps -a` and `docker compose logs --tail=50 app-init`.
9. Run `docker compose exec api python -m ai_engineer_lab.services.doctor --llm`.
10. Open the UI, complete login, and test your organization with a chat and a small supported document.

There is no database dump to import and no manual gateway setup for a new installation. Existing installations must preserve their current MLflow encryption passphrase and back up named volumes before upgrading.

## WorkOS configuration

The API creates PKCE state, redirects to AuthKit, validates the callback and JWT, requires a verified email and active organization membership, then stores an opaque session in PostgreSQL. Mutating cookie requests require a CSRF header. Membership is rechecked on authenticated requests.

```env
AUTH_ENABLED=true
WORKOS_REDIRECT_URI=http://localhost:8000/auth/callback
AUTH_API_URL=http://localhost:8000
AUTH_RETURN_URLS=["http://localhost:3000/app","http://localhost:3000/app/chat","http://localhost:3000/app/documents","http://localhost:3000/app/agents"]
AUTH_COOKIE_SECURE=false
```

Use `localhost` consistently. Mixing `127.0.0.1` loses the host-only browser cookie. `API_BASE_URL=http://apisix:9080` is used only while building the Compose UI image and is not a WorkOS redirect. Production HTTPS requires secure cookies and one public hostname for API and UI URLs.

`AUTH_ENABLED=false` is limited to `ENVIRONMENT=local` and grants development administrator behavior. Organization document routes still require a verified tenant. See [Local setup](docs/SETUP.md#workos-authkit) for issuer, audience, organization, role, and callback details.

## Ollama configuration

- `OLLAMA_MODEL=llama3.2:1b` is the upstream Ollama tag.
- `LLM_MODEL=local-llama32` is the MLflow endpoint created by `app-init`.
- `OLLAMA_BASE_URL=http://host.docker.internal:11434/v1` is used by MLflow inside Docker.
- Application code calls `http://mlflow:5000/gateway/mlflow/v1`, not Ollama directly.

If Docker cannot reach Ollama, configure Ollama to listen on an interface reachable from Docker and firewall port 11434 to the Docker host/bridge. Official platform commands and Windows/WSL notes are in [Local setup](docs/SETUP.md#ollama). A non-loopback Ollama listener has no built-in authentication.

## Repository structure

```text
.
├── data/                         # Versioned sample/evaluation inputs; local uploads ignored
├── docker/                       # Images, Compose stack/overlays, gateway, monitoring
├── docs/                         # Architecture, setup, and operational runbooks
│   └── architecture/             # Editable diagrams for active components
├── frontend/                     # Next.js/React UI, API client, components, tests
├── loadtests/                    # Locust and job benchmarks
├── scripts/                      # Setup, quality gates, release, and operator tools
├── src/ai_engineer_lab/
│   ├── api/                      # FastAPI app, routers, middleware, dependencies
│   ├── authentication/           # WorkOS login and JWT/session store
│   ├── authz/                    # Tenant/role/ownership policy
│   ├── caching/                  # Redis exact and PostgreSQL semantic caches
│   ├── clients/                  # Gateway and application API clients
│   ├── core/                     # Configuration, logging, pricing, context
│   ├── datasets/                 # Dataset loaders and MLflow integration
│   ├── evaluation/               # Offline scorers, LLM judge, feedback
│   ├── graphs/                   # LangGraph agents, routing, tools, workflows
│   ├── jobs/                     # Durable jobs, migrations, handlers
│   ├── messaging/                # RabbitMQ topology, relay, workers
│   ├── persistence/              # Checkpoints, memory, chats, approval ledger
│   ├── prompts/                  # Packaged YAML prompt registry/templates
│   ├── rag/                      # Extraction, versions, retrieval, storage
│   ├── services/                 # Startup bootstrap and diagnostics
│   └── tracking/                 # MLflow runs, traces, workspaces, costs
├── tests/                        # Unit, integration, and opt-in chaos tests
├── compose.yaml                  # Root base-stack entry point
├── pyproject.toml                # Package and tool configuration
└── uv.lock                       # Reproducible dependency resolution
```

The [frontend guide](docs/FRONTEND.md) documents the React/Node.js structure, WorkOS flow, API proxy and development commands.

## Configuration reference

The complete safe template is [.env.example](.env.example).

| Variable | Required | Default / purpose |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | Yes | Generated local database password |
| `MLFLOW_CRYPTO_KEK_PASSPHRASE` | Yes | Encrypts gateway connections; must remain stable |
| `WORKOS_API_KEY`, `WORKOS_CLIENT_ID` | With auth | WorkOS application credentials |
| `WORKOS_COOKIE_PASSWORD` | With auth | Generated Fernet key |
| `WORKOS_ORGANIZATION_ID` | Optional | Restrict/target one organization |
| `WORKOS_ISSUER`, `WORKOS_AUDIENCE` | Conditional | JWT issuer and optional audience |
| `OLLAMA_MODEL` | No | `llama3.2:1b`, upstream model |
| `OLLAMA_BASE_URL` | No | `http://host.docker.internal:11434/v1` |
| `LLM_MODEL`, `LLM_ENDPOINTS` | No | Default/allowed MLflow endpoints |
| `GATEWAY_PORT`, `UI_PORT`, `MLFLOW_PORT` | No | 8000, 3000, 5000 on loopback |
| `RAG_*` | No | Upload, extraction, chunking, retrieval, publication |
| `CHAT_HISTORY_*`, `LLM_PRICING` | No | Conversation retention/context and costs |
| `GUARDRAILS_*`, `DAILY_TOKEN_BUDGET`, `TENANT_*` | No | Safety and best-effort quotas |
| `RABBITMQ_*` | Optional overlay | Broker roles and workers |
| `SEAWEEDFS_*`, `DOCUMENT_STORAGE_*` | Optional overlay | Original-file storage |
| `GRAFANA_ADMIN_PASSWORD` | Monitoring overlay | Grafana administrator |

[Configuration reference](docs/CONFIGURATION.md) documents every settings group, precedence, service boundaries, JSON formats, optional overlays, and rotation constraints.

## Running and testing

```bash
docker compose up -d
docker compose logs -f ui api api-2 mlflow
docker compose stop
docker compose up --build -d
docker compose down                 # keeps named volumes

docker compose config -q
docker compose exec api python -m ai_engineer_lab.services.doctor --llm
uv sync --frozen --extra dev
uv run ruff check src scripts tests --select F
uv run pytest tests/unit -m "not integration and not llm"
uv run python scripts/eval_gate.py
cd frontend && npm ci && npm run lint && npm run typecheck && npm test && npm run build
```

Optional services use Compose overlays documented in [Local setup](docs/SETUP.md#optional-services). Integration tests use a disposable Compose project and explicit opt-in flags. Never run chaos tests against valuable containers or volumes. `docker compose down -v` destroys local state.

Merges to `main` can publish immutable SHA-tagged images to GHCR and deploy them through a protected self-hosted runner. See [GHCR production deployment](docs/deployment.md) for the one-time GitHub and runner setup, health checks, and automatic rollback behavior.

Live prompt and model evaluations use reviewed MLflow datasets. See [Prompt and model drift evaluation](docs/prompt_registry.md#live-prompt-and-model-drift-evaluation) for the scheduled workflow, candidate comparisons, and optional promotion gate.

## Troubleshooting

- `app-init` failure means schema or gateway provisioning did not complete; inspect its logs and rerun it after correction.
- A healthy API does not prove inference; run the doctor with `--llm`.
- Ollama `connection refused` usually means a host bind or firewall issue.
- WorkOS callback errors require an exact registered callback and consistent `localhost` URLs.
- Changing a PostgreSQL password in `.env` does not update an existing role.
- Changing `MLFLOW_CRYPTO_KEK_PASSPHRASE` does not re-encrypt existing connections.
- Redis outages bypass cache and cause quota checks to fail open by design.
- Jobs require the messaging overlay; original downloads require storage.

See [Troubleshooting](docs/TROUBLESHOOTING.md) for actionable checks across every service.

## Security considerations

All published ports bind to `127.0.0.1`, but host processes can still access operator services. MLflow has no application authentication. Workspaces and SQL tenant predicates provide logical isolation, not separate security domains. Redis quotas are not an authoritative billing boundary. Documents, conversations, traces, and artifacts can contain personal data.

Keep `.env`, backups, models, uploads, and generated artifacts out of Git. Rotate or revoke credentials represented in the historical backup before publication, then sanitize or replace history with explicit owner approval. See [Security](SECURITY.md).

## Contributing

Install the locked environment, keep runtime code under `src/ai_engineer_lab`, add behavior-focused tests, and never point unit tests at developer stores. Run the import check, unit tests, quality gate, and `git diff --check` before a pull request. See [Contributing](CONTRIBUTING.md).

## License

No license has been selected or added. Until the owner chooses one, copyright law reserves reuse rights. Options to consider are Apache-2.0 (permissive with an express patent grant), MIT (short permissive terms), or AGPL-3.0 (network copyleft). Add `LICENSE` only after the repository owner approves a specific license.
