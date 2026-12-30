# Provider limits, and a model that is busy or down

(`docs/` is gitignored; this file is local.) Two things, one module (`clients/provider_limits.py`):

1. **Refuse early.** Each model can carry the figures its provider allows per minute. A call that would pass them is refused here,
   with a 429 and `Retry-After`, before the provider would refuse it.
2. **Say it plainly.** The provider's own 429, a timeout, a failed connection or a 5xx are told as "busy" (429) or "not answering"
   (503), with `Retry-After`, in words that name no provider and no limit. They used to be a 500, or (the prompt lab) a 502.

## The figures

On an object of `LLM_GATEWAY_ENDPOINTS`, all optional, all per minute, 0 or absent = not enforced:

| Field | What the provider's console calls it |
|---|---|
| `rpm` | Requests |
| `input_tpm` | Input tokens (Anthropic: "excl. cache reads") |
| `output_tpm` | Output tokens |
| `tpm` | Tokens, input and output together (OpenAI's TPM) |

The figures read off the consoles on 2026-11-19, and the 80% to start from:

| Model (endpoint) | Console | Set |
|---|---|---|
| Claude Haiku 5.5 (`Haiku_model`) | 1K requests, 500K input, 80K output | `"rpm":800,"input_tpm":400000,"output_tpm":64000` |
| gpt-6-luna (`Luna_model`) | 5,000 RPM, 2,000,000 TPM | `"rpm":4000,"tpm":1600000` |

Why under the console's figure: the Anthropic limit is the whole organization's ("shared across all workspaces"), and whatever else
uses those keys is not counted here; and tokens are counted when an answer ends, so requests in flight are not yet in the count.
When the tier changes, change the numbers: they are read at start-up, so recreate the API containers.

## How it works

* **Where:** `clients/llm.py` `_guarded`, the one place a model is called. Every route, agent node and job goes through it. A model
  with no figures costs nothing (no Redis call).
* **Requests** are counted when a call is let through (`quota:provider:<endpoint>:rpm:<minute>`). A refused call is not counted
  (it never reaches the provider), so a client that keeps retrying does not hold the count up.
* **Tokens** are counted when the answer ends, from the same usage events the usage ledger is written from
  (`api/rate_limit.py` `record_tokens`): `in`, `out`, `tok` keys. A request with no organization has no events and is not counted.
  An answer whose provider gave no input/output split (a streamed Anthropic answer) is an estimate, added to the **output** count
  and the total: output is the tight figure, so an estimate errs toward refusing early.
* **Fixed one-minute window**, as the organization's per-minute limits: up to twice a figure can pass across a boundary.
* **Fails open**: a Redis that does not answer lets the call go (`limiter_fail_open_total{stage="provider"}`); a count that could
  not be written is `stage="provider_record"`.

## What a person sees

| Cause | Status | Message |
|---|---|---|
| a figure here is used up (`ProviderBusy`) | 429 | The model is busy right now. Please try again in a few seconds. |
| the provider answered 429 | 429 | the same, with the provider's own `Retry-After` (kept between 1 and 60 s; 10 s if none) |
| a gateway or provider 5xx, a timeout, a failed connection | 503 | The model is not answering right now. Please try again shortly. |

A gateway that wraps a provider's 429 in a 5xx is still read as busy when the text says "rate limit". **That relies on what MLflow's
gateway puts in the body, which has not been checked against a real provider 429.**

Non-streaming routes answer `{"detail", "scope": "provider", "retry_after_seconds"}` with the `Retry-After` header
(`api/errors.py` `provider_problem_handler`, registered in `api/main.py`). The streams (`/chat`, `/chat/agent/stream`) send
`event: error` with `{"message", "status", "retry_after"}`: the status line was already sent.

## Background jobs

A job's handler (evaluation, the judge) calls the model through the same place, so it meets the same refusals. `jobs/errors.py`
`classify` reads them with `describe_provider_error`, as the routes do:

| Cause | Job error | Retry |
|---|---|---|
| busy: a figure here used up, or the provider's 429 | `provider_busy`, transient | after its `Retry-After`, and **no attempt is spent** |
| not answering: a 5xx, a timeout, a failed connection | `provider_unavailable`, transient | after its `Retry-After`, and an attempt is spent (it may be a model that is simply gone) |

A busy model is a fact about the minute, not about the job, so it does not use up `JOBS_MAX_ATTEMPTS` (before this, a job that
met a busy minute used up one of its 4 attempts in about 5 s, and could end FAILED). It is bounded: after `JOBS_BUSY_RETRIES`
free retries (default 30, about 5 minutes at the 10 s default wait; 0 turns it off) a busy model counts like any other failure,
so a provider whose 429 never ends (an account out of credit answers 429 too) still ends the job, and the judge and agent
evaluation also have a deadline (`JUDGE_DEADLINE_SECONDS`, `AGENT_EVAL_DEADLINE_SECONDS`). The rule is `spends_attempt` in
`jobs/errors.py`; the worker applies it in `messaging/worker.py`. The workers do not stop pulling jobs while the model is busy:
each job that meets it waits on its own.

## Metrics

* `chat_quota_denied_total{scope="provider_rpm|provider_input_tpm|provider_output_tpm|provider_tpm"}`: refused here.
* `provider_problems_total{kind="limit|rate_limited|unavailable"}`: every failure told as busy or down.
* `limiter_fail_open_total{stage="provider|provider_record"}`.
* `limiter_provider_utilization_ratio{model, scope}`: how close each figure is to its limit, this minute's count over the figure
  (1 = at it, where calls are refused; above 1 = a streamed answer ended over it). `scope` is `rpm`, `input_tpm`, `output_tpm` or `tpm`,
  and only a figure that is set appears. It is noted from the reads and writes the limiter makes anyway, so it costs no Redis call,
  and it is the peak this process saw in the current minute (0 when it saw nothing, and at every new minute). The replicas share one
  count, so query `max by (model, scope)`. The panel "Provider limits used this minute" on the API dashboard shows it. There is no
  alert on it yet. With the figures set at 80% of the console's (the table above), 1 here is about 80% of the provider's real limit.

A timeout is one of these too: a call with no answer for `LLM_TIMEOUT_SECONDS` (180) is a 503 "not answering" (`docs/llm_gateway.md`).

## Not done

* No pre-flight check at admission: a refusal can come in the middle of an agent run (its second or third model call), which then
  ends as an error. The check is per call, the only place that knows which model each call uses.
* The OpenAI SDK retries a provider 429 itself (default 2 times, backing off) before the error reaches the handler; those retries
  are real requests that this count does not see.
* The frontend has not been changed: it shows the message, and a stream's `retry_after` is not yet used.
