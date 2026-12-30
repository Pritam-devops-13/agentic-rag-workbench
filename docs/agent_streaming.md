# The agent screen: watching an agent work

The agent screen (Agents → New run → LangGraph agent) is a conversation. A person asks in the box at the bottom and sees, under
their question, what the agent is doing while it does it, then the answer. It runs on `POST /chat/agent/stream`, which is the
same run as `POST /chat/agent` (same guardrails, limits, saved conversation, usage and MLflow trace) with the steps sent as they
happen. `/chat/agent` is unchanged and still what scripts and the tests of the run itself use.

## What is shown, and what is not

Everything on screen comes from an event the server sent. Nothing is scripted to look busy.

| Event | What the screen shows |
|---|---|
| `route` | "Routed to haiku as a math question" (only when routing chose the model) |
| `agent` | "Agent billing v3 took it" (a library agent, or the supervisor's first pick) |
| `stage` | the live label: "Choosing a tool…", "Writing the answer…" (not listed as a step) |
| `tool_call` / `tool_result` | a tool card: name, input, then result; a spinner, a tick or a cross |
| `handoff` | "front handed over to billing" with the note it gave |
| `done` | the answer (the body `/chat/agent` returns), and the work folds to "Worked in 4.8s · used 2 tools" |
| `error` | the message, with a reference, and Try again |

There is **no "thinking" step and no progress bar**. The models are asked for validated JSON steps, so there is no reasoning text
to show, and the number of steps is the agent's own decision, so a "2 of 3" bar would be invented. The live label and a timer are
what is honest. A tool's input and output are redacted and cut short on the server (500 and 2000 characters) before they leave, so
a card can never show more than a saved trace would.

## Behaviour worth knowing

- **Refusals come before the stream.** An unknown agent, a blocked request, a limit, a bad style: an ordinary HTTP error that the
  screen shows as the run's error, not an event after the stream has begun.
- **A tool that was still running when the run ended** is shown as failed, not spinning.
- **Follow-up questions** continue the same saved conversation: the first answer's `conversation_id` is sent with the next
  question instead of `save_history`. "New conversation" starts again. An answer the server did not save (`history_saved: false`)
  is not continued.
- **Stop** ends the wait, not the run. The run is one blocking block on its own thread and cannot be interrupted from outside, so
  after Stop it finishes on the server: it is still recorded, charged to the usage ledger, and saved to the conversation, and the
  screen says so ("The agent may still finish on the server"). A cooperative cancel (checked between steps) would need the graph
  nodes to look for it; it is not built.
- **What the run holds while it finishes.** Until the run itself ends, not until the client leaves, it keeps this process's stream
  slot (`AGENT_STREAM_MAX_CONCURRENCY`) and the person's and the organization's places in the limiter (`USER_MAX_CONCURRENT_REQUESTS`,
  `TENANT_MAX_CONCURRENT_REQUESTS`): so Stop, or a closed tab, followed by another question cannot pass the caps. The route takes the
  places over from the middleware (`hold_until_run_ends`, `api/middleware.py`) and the run's thread gives them back in its `finally`.
  APISIX's `limit-conn` counts the connection, so it frees its slot at Stop; that one is not tied to the run.
- **The places are a lease, and a long run renews it.** Each place expires `INFLIGHT_TTL_SECONDS` (300) after it was last written,
  so that a killed process cannot hold one for ever. A run can last longer than that (it is bounded by steps and tool timeouts, not
  by time), so while the run goes on a daemon thread renews its places three times per lease (every 100 s at the default),
  independent of the client, the response and the event loop. How it behaves:
  - It renews with `ZADD XX`: it only extends a place that still exists. A place that was given back, or that expired and was
    dropped by someone else's admission, is **not** put back, because it would be a running request that no admission checked
    against a cap. That is counted once as `limiter_fail_open_total{stage="lease_lost"}`, and the thread ends if nothing is left.
    A place that is past its time but not yet dropped is extended: nobody acted on its absence and the run is alive. That is
    counted too, as `stage="lease_late"` (per place): a near miss, meaning renewals were missed for a whole lease. It also
    raises `LimiterFailingOpen` (a warning), and usually follows a Redis outage that already did.
  - Redis not answering: counted as `stage="renew"` and retried after 5 s, not a whole interval later; the lease only lapses if
    Redis stays away for the whole 300 s. Both stages raise `LimiterFailingOpen`.
  - A safety cap: the thread gives up after `INFLIGHT_MAX_SECONDS` (3600, one hour; 0 = no cap) in all, counted once as
    `stage="lease_capped"`. It is a net against a renewal that outlives its run (a bug), which would otherwise hold the places for
    ever. The places are not released then; they stop being renewed and lapse within one lease. Keep it above the longest
    legitimate run: one model call can take `LLM_MAX_RETRIES + 1` times `LLM_TIMEOUT_SECONDS` (6 minutes at the defaults, 1 retry
    and 180 s), and a run is several. A model that keeps failing is refused at once by its breaker (`docs/llm_gateway.md`), so a
    run does not wait out that time again and again.
  - The thread ends when the run does (the run's `finally` gives the places back, which stops it). If the run's task ends without
    the run ever starting, a completion callback ends the stream, gives back this process's stream slot and the places.
  - A killed process renews nothing, so its places are gone within `INFLIGHT_TTL_SECONDS`. That is why the lease is not made
    longer, and why it is not made much shorter: `/chat` and the blocking `/chat/agent` do not renew (they are bounded by the
    gateway's 200 s), so it must stay above that.
  - Not covered: `/chat` and `/chat/agent` still release at the end of the response and do not renew; a run is not cancellable
    (Stop does not cancel it), so it holds its places until it finishes.
- **The gateway must not buffer the stream.** `/chat/agent/stream` is on the same APISIX route as `/chat` (`chat-stream`), which
  turns response buffering off; `tests/unit/test_gateway_config.py` pins both paths.
- The reply style (the "How should it answer?" panel) reaches the answer step only, exactly as for `/chat/agent`
  (`docs/chat_reply_style.md`).

## Where the code is

- Server: `api/routes.py` (`chat_agent_stream`, `_agent_prepare`, `_agent_execute`), `core/agent_events.py` (the channel; a no-op
  when nothing listens, so `/chat/agent` is untouched), events emitted by `graphs/agent.py` and `graphs/supervisor.py`.
- Screen: `features/agents/agent-chat.tsx`, `working-block.tsx` (work block and tool card); `lib/agent-stream.ts` (the pure state
  of a run, built one event at a time), `lib/sse.ts` (frames and the reader).
- Tests: `tests/unit/test_chat_agent_stream.py`; `agent-chat.test.tsx`, `working-block.test.tsx`, `agent-stream.test.ts`,
  `sse.test.ts`.

## Not verified against the running stack

Everything above is covered by unit tests with a fake model and a fake stream. Not yet seen: the stream through APISIX and a
real model (chunks arriving as they happen, not all at the end), and how the screen looks at real widths. After a rebuild
(`up -d --build`, with the usual compose files), ask the built-in agent "What is 18% of 2,450, plus 75?" and watch for the
calculator card to appear before the answer does. If it all arrives at once, the gateway is buffering.
