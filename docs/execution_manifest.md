# The execution manifest and the run policy

A supervisor run takes several steps over several agents. Before the manifest, every step looked its agent and its stage
prompts up again, so a promotion, a rollback or a prompt edit that landed between two steps changed the run under its own
feet (step 1 on version 3, step 2 on version 4, `agent_versions` showing only the last one it saw). Now a run resolves
everything it is made of **once, when it starts**, and every later step reads that and nothing else.

Version consistency and authorization consistency are different problems, so they are two objects:

| Kind of information | Where it lives | When it is decided |
|---|---|---|
| **Execution configuration**: agent versions with instructions and spec (hand-offs are inside the spec), stage prompt texts, each agent's resolved model, limits, tool fingerprints, code revision | the manifest (`agents/manifest.py`) | once, at the start; frozen |
| **Execution state**: current agent, step, observations, tokens spent, the answer | the graph state | every node |
| **Live policy**: who may run what, who may call which tool | a `RunPolicy` (`agents/policy.py`) | asked again at each boundary |

Freezing the version must not freeze the permission. An administrator who revokes someone's access while their run is going
is felt at the run's next boundary, though it still runs the version it started with.

## The manifest

The graph's first node (`manifest`) builds it: the agents the asker may run (the pinned version for a requested agent, the
production version for the rest), the registry prompts the run will use (`agent_step`; the choice prompt only when the
supervisor has to choose), the model each agent's spec names checked against the server's endpoints, the limits
(`MAX_HANDOFFS`, `MAX_ATTEMPTS`, the token budget `AGENT_RUN_TOKEN_BUDGET` and the answer estimate
`AGENT_OUTPUT_ESTIMATE_TOKENS`) and a fingerprint of each tool an agent can use.

* It is stored in the state as plain JSON with a keep-first reducer, so no later node can replace it, and so a checkpoint of
  the state (a resumed human-in-the-loop run) holds the same versions and prompts.
* `manifest_id` fingerprints everything except the time: equal ids mean equal configuration.
* The id is **checked every time the manifest is read**: each node recomputes it from the content, and a manifest that was changed,
  cut short or damaged (in a stored checkpoint, say) stops the run with `ManifestCorrupt` before any model call. The manifest's
  objects are not deep-frozen, because nodes rebuild it from the state's JSON each time, so a change made inside one node never
  reaches the next; the id check is what guards the stored copy.
* A protocol that reads a registry prompt must list it in `prompts`. A prompt that is not in the manifest is an error
  (`PromptNotPinned`), never a quiet read of the live registry.
* Tools are code, not versioned artifacts: the manifest records the code revision (`GIT_SHA`) and a fingerprint of what the
  model is told about each tool and how long it may run. There is no tool versioning.

* The model a step runs on is frozen too: each agent's own endpoint when its spec names one the server allows, else
  `default_model`, the endpoint of the request (or the server's `LLM_MODEL`) at the time the manifest was made. A step asks
  `manifest.effective_model(agent)`, so it does not depend on what the calling context holds later. It is part of the id.
* `agent_config(definition, settings)` gives the same facts for one agent version outside a run (model, definition fingerprint, tool
  fingerprints, code revision); the evaluation job records it and the Versions screen compares it (docs/agent_evaluation.md).

Where to see it: the `[manifest] <id>: agents ..., stage prompts ..., model ..., code ...` line at the top of the run's trace; the
`manifest_id` and `code_revision` tags on the MLflow trace (each agent entered also gets its own `agent_version` tag, as
before); the `manifest_id` and `code_revision` parameters of the MLflow run `run_supervisor` records.

## The policy

Boundaries: **an agent's step** (this includes arriving by a hand-off) and **a tool call**. Each asks `authorize_agent` /
`authorize_tool` and gets allowed, denied or **unverified**:

| Answer | The run |
|---|---|
| allowed | goes on |
| denied | ends: "Agent 'x' is no longer available." / "The tool 'x' is not permitted for this request, so the run was stopped." |
| unverified (the source could not be reached) | ends: "Your permission to run this could not be verified, so the run was stopped." A permission that cannot be checked is not a permission that is held. |

`RefreshingPolicy` is the live shape: it holds what the person may do (`Grants`: which agents, which tool permissions), asks its
source at most once per TTL, and when the source fails it does not fall back on its last answer, it answers unverified until the
source answers again. **The TTL is the longest a revocation can go unnoticed by a run that is already going**; a run started after
the revocation is refused at once. A run with no asker (an evaluation an administrator started, a script) uses its `allowed_agents`
list as before and enforces no tool permission.

### `/chat/agent`

`_agent_execute` builds the run's policy with `api/agent_access.live_run_policy`: the request's own answer ("which agents may this
person run", already worked out to refuse a 404) seeds it, so the run does not ask twice in its first moments. After
`AGENT_POLICY_TTL_SECONDS` (default 15; 0 asks at every check, one WorkOS question per workspace agent each time) the source asks
again: the catalog's placements through `visible_names` (WorkOS, per workspace agent) and the tool permissions through the role
table. This covers `/chat/agent` and `/chat/agent/stream`.

What is live and what is not: a workspace role removed in WorkOS is felt within the TTL. A role change (`admin` to `member`) is
**not**: the person's role comes from their session record (`AuthenticatedUser.role`), so it holds for the session's life. The seam
turns its own failures (including a WorkOS error) into a denial, so such an outage arrives as "no longer available" rather than
"could not be verified". Still closed, worded differently. When the catalog itself cannot be read at a refresh the answer is
unverified.

## Tool audit

Each tool declares what it does beyond computing (`effect`) and, if that is more than nothing, the permission a caller needs
(`requires`, the value of an `authz.Action`). The table is also written longhand in `tests/unit/test_tool_audit.py`, so adding a
tool means answering these questions.

| Tool | Effect | Sends text out | Billed | Needs |
|---|---|---|---|---|
| `calculator` | local | no | no | nothing (a whitelisted arithmetic evaluator, no `eval`) |
| `date` | local | no | no | nothing |
| `lookup` | local | no | no | nothing (a fixed dictionary) |
| `web_search` | external | yes (the question, after PII redaction, to the model provider) | yes, per search | `tool:web_search` |

An external tool must name its permission (a test enforces it), and the permission must be an `Action`, be in the role table and
be registered in `agent_access.TOOL_ACTIONS` (a tool naming one that is not is held by nobody). `tool:web_search` is held by
`admin` and `member` today, so nothing changed when it was added; removing it from a role in `authz/backend.py` is the switch.
It is still gated, as before, by the endpoint's `web_search` capability, `WEB_SEARCH_ENABLED`, the per-run cap, allowed domains
and the guardrails.

Two layers, because they answer different questions. **Offered**: on each step only the tools the person may use are shown to the
model, so a permission they never held does not end a run when the model picks the tool (the trace says `[policy] ... not
offered`). **Called**: the policy is asked again where the tool is run, so a permission lost after the offer stops the run there.

## The token budget

A run may spend `AGENT_RUN_TOKEN_BUDGET` tokens (default 6000) in all: the supervisor's choice, every agent step, every hand-off. It is
frozen into the manifest, so a settings change does not move a run that is going.

It is checked **before** a model call, not after one (`core/token_allowance.py`). The old check, `guard_token_budget`, asks whether the
run has *already* spent its budget, so it stops the call after the one that crossed the line; a run with 5,900 of 6,000 spent still
sent a call that could cost 4,000 more. Now the node about to call the model says how much the run has left (`token_allowance`), and
the one place a model is called (`clients/llm.py: _guarded`, beside the deadline and the circuit breaker) estimates the call:

> prompt tokens (about one token per 3 characters, plus 4 per message) **+** the call's `max_tokens`, or `AGENT_OUTPUT_ESTIMATE_TOKENS` when it sets none

and refuses the call (`TokenBudgetExceeded`, before anything is counted or sent, and not a failure of the model for the breaker) when that
is more than is left. A call that is sent takes the tokens the provider reported off what is left. What happens next is the node's:

* **the supervisor's choice** cannot be afforded: the default agent is used (the trace says so);
* **an agent step** cannot be afforded: the run ends with "Token budget exceeded before an answer could be produced.", with the tokens
  already spent counted as always (usage, daily budget, MLflow).

The cheap look-back check stays in front of both, so a run already over its budget never builds a prompt.

A call the provider rejects because of `max_tokens` is sent again without it (some models only take another parameter). That second
try has no bound on its answer, so it is checked again with the estimate in its place, and refused if the estimate does not fit.

**What it does not guarantee.** The prompt is an estimate (3 characters a token is on the safe side for English, not for every
language), and without `max_tokens` the answer's size is an estimate too: the model may write more. So this is a margin, not a hard
cap. An agent that must stay inside the budget sets `max_tokens`; one whose `max_tokens` is at or above the whole budget can never
make a call; saving such an agent returns a warning (`warnings` in the agent's detail). The provider's reported usage is still what is billed and counted.

Outside a run (a route that is not an agent run, a background job, a test) there is no allowance and nothing is checked.

## The graph

`manifest` resolves; `supervisor` picks the first agent; `plan` is one model step and ends in a decision (`action`) that does
nothing by itself; `act` runs a tool; `handoff` passes the run on. A node that reaches outside the run owns the rules for it:
`act` checks the tool is one the pinned agent has and asks the policy again; `handoff` checks the target is in the manifest, not
already in the chain, and within the cap. (The MLflow span of `plan` is still called `agent`, so the cost breakdown by stage keeps
its names; `act` is `tool`.)

## The built-in agent (`agent="agent"`, the default of `/chat/agent`)

It is not a catalog agent and has no manifest, but it is not a way around the supervisor's guards:

* **Tool permission.** `/chat/agent` gives it the same live policy (`run_agent(policy=...)`; the policy travels as context
  inside the graph, like the model and the reply style). The router is offered only the tools the asker may use; when they may
  use none, the router is not asked. The policy is asked again in `execute_tool`, so a tool the model picked anyway, or a
  permission lost after the offer, ends the run there with the same messages as the supervisor's (denied: "not permitted";
  could not be checked: the unverified message). The policy is asked as `(built-in)` (`BUILTIN_AGENT`), a name that is always
  allowed to run, so only the tool's own permission counts, and that no catalog agent can have.
* **Token budget.** One number for both graphs, `AGENT_RUN_TOKEN_BUDGET`: it ends a run that has spent it and, before each model
  call, refuses one that would not fit (router: it answers with what there is; answer: "Token budget exceeded ..."). The old
  fixed ceiling of 4000 in this graph is gone, so its default is now 6000.
* A run with no policy (the command line, a call from code) enforces no tool permission, as before.

## Stopping a run (`core/cancellation.py`, `api/run_control.py`)

Pressing Stop used to close only the stream: the run went on to its end on the server, spending tokens and holding the person's places
in the limiter. Now a stop is a flag the run looks at where it is about to start something that costs:

* **Where.** Before every model call (`clients/llm.py`, ahead of the token allowance, the deadline and the breaker, so a stop is
  never a failure of the model) and before every tool (`graphs/guards.py: safe_run_tool`). Every step of both graphs begins with
  one of the two, so no step starts after the flag is seen. This is cooperative: a model call already sent is not taken back (the
  provider may bill it), a tool's thread runs on until it ends, and a run past its last model call just finishes and answers.
* **How it travels.** `/chat/agent/stream` makes a run id of its own for each run (never taken from the client) and sends it as the
  first event, `run` (`run_id`, `cancellable`). The run's record (`agent:run:<id>`: who started it) and the flag
  (`agent:cancel:<id>`) are in the state Redis with a 1-hour lifetime, and removed when the run ends, so a stop sent to one replica is
  seen by the replica that runs it. `POST /chat/agent/runs/{run_id}/stop` (202) writes the flag.
* **Who.** Only the person who started the run, in the same organization. An unknown, finished or someone else's run is the same
  404, so the route cannot be used to find out which runs exist. The id must be 32 lowercase hex characters (422 otherwise).
* **How it ends.** The stream sends `cancelled` (not `done`, not `error`); what the run's model calls already used is counted, as
  for a run that ran out of time (`agent_run_cancelled_total`). Nothing is saved to the conversation for a stopped run.
* **When Redis is away.** Reading the flag fails open ("not stopped": a courtesy must not end runs; counted in
  `limiter_fail_open_total` as `cancel_read`). A run whose record cannot be written says `cancellable: false` (`cancel_register`) and
  the screen's Stop only closes the stream, as before. A stop that cannot be written is a 503, so the person knows it did not take.
* **The screen.** Stop sends the stop and keeps listening ("Stopping after the step it is on…"); the button then reads "Close now",
  which closes the stream as the old Stop did. A 404 on the stop (the run ended by itself) waits for its own last event; any other
  failure closes the stream. A run the person stopped shows as "Stopped at your request", not as an error.
* **Not covered.** The non-streaming `/chat/agent` is not stoppable (the client has no id until it is over), and a run on a
  background job (`async_jobs`) has its own cancellation. Nothing stops a run that is blocked inside one slow model call earlier than
  that call's timeout (and the run's deadline).

## Not done yet

* **Role changes mid-run** are not felt (see above): they follow the session.
* The single-agent graph (`graphs/agent.py`) still has **no manifest**: it reads the stage prompts from the registry as it
  always did, and does not pin a model. It does have the two run guards (next section).
* A tool's permission is a role-table action, not yet per workspace or per agent.
* No approval step (human in the loop) inside the supervisor yet.
* A tool that calls a model itself (web search) is not charged to the run's token allowance.
* The prompt estimate is characters, not a tokenizer's count; a log of estimate against the provider's reported prompt tokens would
  show how far off it is for your models, and has not been made.
* The promotion gate (docs/agent_evaluation.md) is enforced and recorded by the API, and the screen asks for the override reason and shows
  an override on the version.
