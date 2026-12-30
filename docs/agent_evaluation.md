# Evaluating an agent version

Before a staged agent version goes live, an administrator can run it and the live version on the same questions and see
how they compare. It is on demand (the **Evaluate** button on the Agent library's Versions table), not scheduled: it is the
one check that can happen *before* a bad version is live. A scheduled judge over recent chats (`/eval/judge`, the
`eval.judge` job) measures what is already live, and is a different thing.

## What happens

`POST /jobs` with `{"type": "eval.agent", "params": {"agent": "billing", "version": 3, "questions": ["...", ...]}}`
(administrators; the screen does this) queues a background job on the same lane as the judge (`worker-eval`, one job at a time, because the model is shared; an evaluation therefore waits behind a judge run that is already going).
For each question it:

1. asks the evaluated version and the version live now, through the real supervisor graph (the same code `/chat/agent` runs,
   versions pinned by number, the same model for both), one trace each in the `experiment-eval-agents` experiment;
2. has the judge model grade each answer (0 to 1);
3. stops starting new questions once 150,000 tokens have been used, and says so in the result.

Then it records:

| Where | What |
|---|---|
| the version's registry tag `eval.summary` | the small summary the screen shows: score, pass rate, failures, tokens and steps per question, wins/losses/ties, warnings, the stage prompt versions it was measured under |
| one MLflow run in `experiment-eval-agents` | the same figures as metrics, tagged with `prompt.<stage>` versions, `eval.agent`, `eval.model`; `cases.json` with every question, answer and grade (sensitive values masked); the run is found by the job's id so a retry leaves one |

Limits: 20 questions of up to 2000 characters. One evaluation of an agent at a time (a second is a 409). Only the
organization's own agents can be evaluated.

## The policy: warn by default, an optional gate

By default a lower average score (0.05 or more), more failures than the live version, a small sample (under 5 questions), or an
early stop produce a **warning**, shown in the Versions table and again, with the score, in the confirmation for making the version
live. Nothing stops the promotion.

A score goes **out of date** when the live version has changed since (it was compared with a version that is no longer live)
or a stage prompt (`agent_step`, `agent_router`, ...) has moved to another version, or **what the agent runs under** has
changed. The screen says which.

What an evaluation ran under is recorded with its score (`config` in the `eval.summary` tag, taken before the first answer):
the endpoint the agent would call (its own, else the server's default `LLM_MODEL`), the fingerprint of its definition, the
fingerprint of each tool it may call, and the code revision (`GIT_SHA`). It is compared with the same thing computed now:

| Changed since the evaluation | Effect |
| --- | --- |
| The model (the agent's own, or the default when it names none) | out of date: blocks the gate |
| The agent's definition | out of date: blocks the gate |
| A tool it may call (its description, example or timeout), or a tool added or removed | out of date: blocks the gate |
| The code revision only | a warning on the version; the gate still passes (every deploy changes it) |

An evaluation made before this was recorded has no configuration and is never called out of date for it. A code revision of
`unknown` (outside a built image) is never compared. Reading the current configuration costs one registry read per version that has an evaluation.

### The gate (`AGENT_PROMOTION_GATE=require_eval`)

An operator can make a promotion need a good evaluation. It is a server setting, not part of an agent's definition, so a version
cannot switch off its own gate. With it on, promoting a version that is **newer than the live one** is refused (409, with every
reason) unless all of these hold:

| Check | Setting | Default |
| --- | --- | --- |
| It has an evaluation | | |
| The evaluation is not out of date (live version and stage prompts as they were measured) | | |
| It ran at least this many questions | `AGENT_GATE_MIN_QUESTIONS` | 5 |
| Some answers could be scored, and their average is at least | `AGENT_GATE_MIN_SCORE` | 0.6 |
| The average is not below the live version's by more than | `AGENT_GATE_MAX_DROP` | 0.05 |
| It did not fail on more questions than the live version | | |

Promoting with an **override reason** (10 to 300 characters; `override_reason` in `POST /agents/{name}/promote`) goes ahead
anyway. The reason, the person (`by`), the time and the reasons the gate gave are written to the version as the
`promotion.gate` tag (`outcome: overridden`) and the promotion is logged at WARNING. A version that passes is recorded as
`passed`. Anyone who may promote may override: the gate is a deliberate step with a record, not a separation of duties.

* **Rolling back is never gated.** Returning to an older version is how a bad promotion is undone, and it must not wait for an
  evaluation. A rollback is a return to a version that **was live before**, which is known from its promotion record; a lower
  version number alone does not make it one. Otherwise a version that was staged, never evaluated and never live could go live by
  being older than the one that is. An older version with no record is gated like any other, and its refusal says why ("It has
  never been live, so promoting it is not a rollback."). Versions that were live before records existed have none, so rolling back
  to one of them needs an override reason once; the promotion then records it and it is a plain rollback from then on.
  A rollback writes no record, so the record of how that version first went live is kept; the rollback is in the log.
* **Going forward again is gated again.** A version that was rolled back, perhaps for being bad, is not exempt on its way back up:
  being live once does not excuse the next move forward. Its old evaluation is still accepted if it still describes what is live.
  Promoting the version that is already live changes nothing.
* The first version of a new agent goes live at once and is not gated (there is nothing to compare it with); it is recorded as
  `created`, with who made it, which is what makes a later rollback to it a rollback.
* **The snapshot comes first.** Before the alias moves, the version's tracking snapshot (the LoggedModel its traces link to) is made.
  If the tracking server will not make it, the promotion is refused with a 503 and nothing has changed, rather than the version
  being live without its lineage. (`create` keeps its order: a failure between registering and going live would leave an agent that
  exists, so cannot be created again, with nothing live.)
* **Shadow mode.** With the gate off (`warn`) every promotion is still recorded, as `ungated`, together with what the gate *would*
  have said. Read those records for a while before turning the gate on, to see how many promotions it would have stopped.
* The agent's detail (`GET /agents/{name}`) carries `promotion_gate`, and for each version a `promotion` record and, while the gate
  is on, a `gate` (`passed`, `reasons`) for versions that promoting would gate.
* **On the screen.** Both places a version is made live (the Promote to live button for the staging version, and the Versions table)
  show the gate's reasons when the version would be refused, and ask "Why make it live anyway?". The button stays off until the
  reason is 10 to 300 characters long once trimmed (the server counts it the same way), and the reason goes to the server as
  `override_reason`. A version that passes, a rollback, and a server with the gate off show the same confirmation as before.
  The Evaluate panel says a reason is needed instead of "never blocks a promotion". If the server refuses a promotion the screen had
  not expected (an evaluation that went stale after the page loaded), the refusal is shown and the agent is fetched again, so the
  next try asks for a reason. A version that went live past the gate shows, in the Versions table, when and why (the person's id is
  in the tooltip). Passed and ungated promotions are not shown; they are in the `promotion.gate` tag and the API.
* Failing to write the record is logged and does not fail the promotion: the version is already live by then.

**What the gate is and is not.** It makes "someone evaluated this against the live version, recently" a precondition, and leaves
a paper trail when that is waived. It is not a statistical guarantee: the judge is a small model and 5 to 20 questions cannot prove
a version is better, only that it is not obviously worse on those questions. The figures are floors, not proof; raise
`AGENT_GATE_MIN_QUESTIONS` and the number of questions you run together if you want it to mean more.

## Failure handling

* An answer that raises, or is empty, counts as a failure with score 0.
* The model or network being unavailable (connection, timeout, rate limit, server error) is *not* scored: the attempt ends and the
  job retries, continuing at the first question without a saved result. An outage must not make a version look bad.
* A judge reply that cannot be read leaves that answer unscored; it is left out of both versions' means.
* A version or agent that does not exist fails the job at once with a message.

## By hand

```bash
export TOKEN=<administrator access token>
python scripts/smoke_agent_eval.py        # needs the worker-eval service (q.eval.judge) and a model that answers
```

`GET /agents/{name}/recent-questions` returns the newest distinct questions this organization put to the agent, read from
its traces, to start an evaluation from.

## Generation settings of an agent

An agent version may set how its model is sampled, next to `model`, `tools` and `max_steps` in its spec (the `agent.spec`
tag, so they are versioned, snapshotted and compared like the rest):

| Setting | Allowed | Default (not set) |
|---|---|---|
| `max_tokens` | 1 to 32768 | not sent: the provider's own limit |
| `top_p` | above 0 up to 1 | not sent |
| `temperature` | 0 to 2 | 0, as the code has always used |

* Applied at every model call of that agent's steps (`clients/llm.py` `use_llm_sampling`, read in `graphs/agent.py`
  `_chat`), and only there: the supervisor's own agent-selection call, the built-in agent, plain chat and RAG are unchanged,
  and an agent that sets nothing behaves exactly as before. A hand-off ends the settings: the next agent uses its own.
* **A change is a new version.** Add a version with the new values, it waits on `staging`, and promoting it makes it live;
  the evaluation above compares it with the live one. A spec that sets none of the three keeps its fingerprint
  (`spec_hash`), so existing snapshots are not recreated.
* **No `top_k`.** It is provider-specific (Ollama takes it, OpenAI and Azure do not). The `top_k` of `/rag/query` and channels
  is how many document chunks retrieval returns, not sampling.
* The response cache is only used by `/chat`, never by `/chat/agent`, so nothing needs to be keyed by these settings.
* `max_tokens` too low cuts the agent's JSON reply short; the step is then retried as an invalid reply and can end in the
  raw-text fallback. Treat it as a ceiling, not a target.
* `GET /agents/{name}` returns the three values (`null` where unset). `POST /chat/agent` answers with `latency_s` (the run's
  wall time, routing included), and a saved turn keeps `model`, `total_tokens`, `latency_s` and `cached` in its message
  metadata, which `GET /conversations/{id}` returns to the owner.

## Agent playground fields and guardrail policy

**On every `/chat/agent` answer** (the studio's playground and the run panels): `latency_s` (wall time of the run),
`total_tokens`, and two more fields.

* `cost_usd`: the run's cost in US dollars, each model call priced by its own model from `LLM_PRICING` (routing call
  included). It is `null` when any call's model has no configured price or no call reported usage: unknown is not zero, and a
  partial sum would understate the run. The same figure is saved in the answer's metadata of a saved conversation.
* `trace_id`: the MLflow trace of the run (the same id saved with the answer), `null` when tracing gave none.

**`GET /agents/guardrails`** (anyone who may read agents) returns the guardrail policy every chat and agent run goes
through. It is organization-wide and read-only; there are no per-agent overrides (`per_agent_overrides: false`).

| Field | Meaning |
|---|---|
| `mode` | `enforce` blocks attacks and unsafe requests and redacts answers; `monitor` only counts and logs; `off` does nothing (`GUARDRAILS_MODE`) |
| `input_checks` | prompt injection, and unsafe requests (violence, self-harm, illegal activity, hate speech); checked before any model is asked |
| `output_pii` / `output_redacts` | `redact` replaces PII and secrets in answers (the list comes from `REDACTION_PATTERNS`); `allow` leaves them (`GUARDRAILS_OUTPUT_PII`) |
| `daily_token_budget` | tokens per person per day |
| `tenant_daily_token_quota`, `tenant_requests_per_minute` | the caller's organization (`TENANT_QUOTAS` override applied); 0 = no limit |

`guardrails` is a reserved agent name (like `agent`, `auto`, `options`), so the route can never be hidden by an agent.
Code: `api/agent_routes.py` (`guardrail_policy`), `api/guardrails.py`, `evaluation/guardrails.py`.
