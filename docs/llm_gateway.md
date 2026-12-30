# Models through the MLflow AI Gateway

(`docs/` is gitignored; this file is local.) Every model the app uses is reached as `API -> MLflow AI Gateway -> provider`.
The app only ever names a **gateway endpoint** (`LLM_MODEL`, `LLM_ENDPOINTS`, `LLM_*_MODEL`); which provider and
model sit behind it is created once, by the bootstrap step (`app-init`, `services/bootstrap.py gateway`).

## Default: Ollama

With nothing set, bootstrap creates one endpoint named `LLM_MODEL` (default `local-llama32`) for the Ollama server at
`OLLAMA_BASE_URL` running `OLLAMA_MODEL`. Existing deployments are untouched: same names, nothing recreated.

## Add a model

Edit `.env` only (see the comments in `.env.example`):

1. Append one object to `LLM_GATEWAY_ENDPOINTS` (one line, in single quotes).
2. Put its key in the variable the entry names (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `MISTRAL_API_KEY`,
   `COHERE_API_KEY`, `TOGETHER_API_KEY`, `GROQ_API_KEY`, `DEEPSEEK_API_KEY`, `XAI_API_KEY`, `OPENROUTER_API_KEY`,
   `AZURE_OPENAI_API_KEY` and the three `AWS_*` ones already reach the init step).
3. Add its price to `LLM_PRICING`.
4. `docker compose -f docker/docker-compose.mlflow.yml --env-file .env up -d app-init`, then recreate the API.

The models the app may call (`LLM_ENDPOINTS`) and the default model (`LLM_MODEL`) follow `LLM_GATEWAY_ENDPOINTS` when they are not
set (a blank line is not set; the default is the first entry). Set `LLM_ENDPOINTS` only to allow a model made by hand in MLflow,
or fewer than the list. A provider whose key variable is not in the list above needs one line under `app-init` in
`docker-compose.mlflow.yml`. Which organizations may use the new model is the supervisor's: see docs/limits.md (a new model is open
to every organization that follows the platform default, unless the default list leaves it out).

| Field | Meaning |
|---|---|
| `name` | the gateway endpoint name the app will use |
| `provider` | MLflow's provider name, handed over as written (`openai`, `azure`, `anthropic`, `gemini`, `bedrock`, ...) |
| `model` | the upstream model (or Azure deployment) name |
| `api_base` | optional, becomes `auth_config.api_base` |
| `auth_config` | optional, provider-specific settings handed over as written (Azure `api_version`, AWS region, ...) |
| `secret_env` | secret field -> name of the environment variable that holds it (`{"api_key":"AZURE_OPENAI_API_KEY"}`) |
| `secret_value` | fixed non-sensitive secret fields (a local server that ignores its key). Never put a real key here |
| `connection` | optional suffix of the secret and model-definition names (default: the provider) |

Example (one line in `.env`):

```
LLM_GATEWAY_ENDPOINTS='[{"name":"gpt4o","provider":"azure","model":"gpt-4o","api_base":"https://ACME.openai.azure.com","auth_config":{"api_version":"2024-06-01"},"secret_env":{"api_key":"AZURE_OPENAI_API_KEY"}}]'
AZURE_OPENAI_API_KEY=...
```

The `provider` string and the `auth_config` keys are MLflow's, not ours: check them in the gateway UI (Create endpoint) or the MLflow
docs for your provider before the first run. A wrong value fails the bootstrap with the HTTP status.

## Rules

* Idempotent: running it again creates nothing. Names are `<name>-<connection>` for the secret and model definition.
* Never overwritten: an endpoint, connection or model definition that exists but differs (another base URL, another model)
  makes bootstrap stop with a message. Change it in MLflow or pick a new `name`. An endpoint made by hand in MLflow with no
  matching connection is left alone.
* Keys: only `app-init` receives provider keys, from `.env` through `docker-compose.mlflow.yml` (`OPENAI_API_KEY`,
  `AZURE_OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `MISTRAL_API_KEY` are already passed through; for any other
  variable add one line under `app-init` and name it in `secret_env`). MLflow stores them encrypted. A missing variable
  stops the step and names it, never its value.
* Rotating a key: bootstrap does not update an existing connection. Change the key in the MLflow UI, or create a new
  entry under a new `name`.
* The MLflow container must be able to reach the provider (outbound HTTPS). Prompts and retrieved document text then leave
  your machine: check the data policy, and keep the guardrails (docs/guardrails.md) on.
* When the model changes, the APISIX `limit-conn` caps (written to protect a local Ollama) should be retuned to the
  provider's rate limits.
* **How long one call may wait (`LLM_TIMEOUT_SECONDS`, 180).** The app's model client gives up on a call that has had no answer for
  this long: for a streamed answer the gap between two chunks, for any other call (an agent's steps) the wait for the whole reply.
  The client tries a call `LLM_MAX_RETRIES + 1` times (a timeout is retried), so a call that never answers costs its run at most
  that many times this, 6 minutes by default. Before this was set the client used its own default, 600 s and two retries, which
  is 30 minutes in all. A timeout is told to the person as "the model is not answering" (503, with `Retry-After`), like any model
  that does not answer. It bounds one call, not a run: a run is several calls (see `docs/agent_streaming.md`). Raise it only for
  a model that is slow to begin a reply that is not streamed; the API replicas and the job workers both read it.
* **How many times a failed attempt is tried again (`LLM_MAX_RETRIES`, 1).** The client's own default is two. One is enough for
  a blip and costs a waiting person at most one extra timeout; a third try of a model that is down only costs more minutes, and
  an agent run (its correction loops) and a job (its own backoff) both retry on their own account above this, so retries
  multiply across the layers. A 429 or 5xx is retried after the provider's `Retry-After` or a short jittered wait (the client's).
* **What the client really sent, and the multiplier.** `provider_calls_total{model}` counts the calls the app makes;
  `provider_attempts_total{model,outcome}` counts every request the client sent for them, retries included (outcome: `ok`,
  `rate_limited`, `client_error`, `server_error`, `timeout`, `connection_error`), and `provider_attempt_seconds{model}` how long
  each took (all of the answer for a call that is not streamed, the start of it for a stream). Attempts over calls is the
  retry amplification: 1 when all is well, up to `LLM_MAX_RETRIES + 1` while a model is failing. The provider limits
  (`docs/provider_limits.md`) count calls, not attempts, so under failure the provider sees more than they do. Not covered: the
  web search passthrough (`clients/web_search.py`) is plain HTTP and is neither counted here nor behind the breaker.
* **A model that keeps failing is left alone (`LLM_BREAKER_FAILURES`, 5; `LLM_BREAKER_OPEN_SECONDS`, 30).** Without it, every call
  to a model that is down holds its run, its stream slot and its person's and organization's places for a whole timeout and a
  retry, and eight such runs fill a replica's stream slots, so the models that are fine become unreachable too. The breaker
  (`clients/provider_health.py`) is per model and per process, in memory (it keeps working when Redis is the thing that is down,
  and costs no call): after that many calls in a row that got no answer (a timeout, a failed connection, a 5xx; a 429 or other 4xx
  is an answer and does not count) it opens, and every call to that model is refused at once as "not answering" (503, with a
  `Retry-After` of the time left) for the open time, give or take a quarter so replicas do not all test it together. Then exactly one
  call is let through: answered, the breaker closes; not, it opens again. The other models are untouched. A job that meets an open
  breaker waits and tries again without losing an attempt, as with a busy model. Series: `provider_breaker_open{model}` (1 while
  open, per process), `provider_breaker_opened_total{model}`, and `provider_problems_total{kind="circuit_open"}` for the calls
  refused. Limits: it sees a call until the answer starts, not what happens in the middle of a stream; a 5xx a model gives for one
  bad request counts like any other; and each replica learns on its own, so it takes a few failed calls on each (each one a
  timeout) before it opens there. 0 turns it off.

## Gateway tracing (`LLM_GATEWAY_TRACING`, off)

Each gateway endpoint has a *usage tracking* switch. On, MLflow records a trace of every call, request and response included, under
the endpoint's **Logs** tab. The endpoints are shared by all organizations and live in the one workspace named by
`LLM_GATEWAY_WORKSPACE` (`default`), so those traces would hold **every organization's prompts and answers together**, visible to
anyone who can open that workspace, and would not say which organization made a call. Each organization's conversations are
recorded in its own MLflow workspace instead (`docs/chat_reply_style.md`, "What is recorded in MLflow").

So it is off. The init step (`app-init`) sets it, every time it runs, on every endpoint it manages (one whose model and key match
`LLM_GATEWAY_ENDPOINTS`): an endpoint made earlier, or switched on in the MLflow screen, is turned off and the step says so. An
endpoint an operator made by hand (no secret of the app's naming) is left as it is. To look at the gateway's logs for a while, set
`LLM_GATEWAY_TRACING=true` and run the init step; set it back afterwards. **Traces already recorded stay where they are**: delete
them in the MLflow screen (the endpoint's Logs, or the gateway experiment) if they hold something that should not be shared.

MLflow's gateway *Budgets* and *Usage* pages work per endpoint and per user, not per organization, for the same reason; the
per-organization budget and cost are this app's own (`docs/limits.md`, `docs/usage_ledger.md`).
