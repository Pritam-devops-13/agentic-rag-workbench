# Web search

(`docs/` is gitignored; this file is local.) A model can answer with the web in two places: a **chat question** with the person's
"Search the web" switch on, and the **`web_search` tool** of an **agent**. The provider runs and bills the search; the app asks for it
through the MLflow gateway's *passthrough* route, because the gateway's OpenAI-compatible route carries only function tools.

| Provider | Route | Tool |
|---|---|---|
| anthropic | `POST /gateway/anthropic/v1/messages` | `web_search_20250305` (`max_uses`, `allowed_domains`) |
| openai | `POST /gateway/openai/v1/responses` | `web_search` (`max_tool_calls`, `filters.allowed_domains`), `store: false` |

`model` in the body is the gateway endpoint name (`Haiku_model`), so the stored key and the endpoint settings are the same as for chat.
Verified: the Anthropic route answers a search on the running gateway (v3.16.0). **Not verified: the OpenAI Responses route for
`gpt-6-luna`** (try it once, below).

## Turn it on

1. On each model that may search, in `LLM_GATEWAY_ENDPOINTS`: `"web_search":true` (anthropic and openai only; any other provider is refused at start).
2. Price it in `LLM_PRICING`: `"search_per_1k":10` (what the provider charges per 1,000 searches). Without it the tokens are priced and the searches are not.
3. Rebuild the API image and recreate the API replicas with `--env-file .env`.

Nothing changes for a model without the flag. Anthropic: web search must be enabled for the organization in the Claude Console
(Settings, Capabilities); if it is off, the call is refused and the person is told it is not available.

Check the OpenAI route on the running gateway:

```
curl -s http://127.0.0.1:5000/gateway/openai/v1/responses -H 'content-type: application/json' \
  -d '{"model":"Luna_model","input":"What is the latest stable Python version?","tools":[{"type":"web_search"}],"store":false}'
```

## What a person sees

* **Chat**: a "Search the web" switch beside the box, only for a model that may search (`GET /chat/models` lists them in `web_search`).
  The answer arrives whole (the provider answers whole), shows "Searching the web..." while it waits, and has a **Sources** button
  under it that opens a side panel with the pages (each opens in a new tab). A saved conversation keeps its sources. The answer is
  never taken from or put in the cache.
* **Agents**: the Tools tab of the agent form has a **Web search: On/Off** switch (it adds or removes `web_search` in the agent's
  tools). The switch is disabled while no model is set up. The built-in agent is offered the tool only while some model is.
  The sources of a run are listed under its answer, as in chat.

## Limits

`WEB_SEARCH_MAX_USES` (3) searches per question; `WEB_SEARCH_TIMEOUT_SECONDS` (60); `WEB_SEARCH_MAX_PER_RUN` (3) uses of the tool in one
agent run; `WEB_SEARCH_ALLOWED_DOMAINS` (blank: any site) the only sites a search may use. A provider that will not take the site limit
fails the search; the limit is never dropped. A search call counts against the model's provider figures (`rpm`, `input_tpm`...), the person's
daily token budget and the organization's quotas, like any call. An agent's tool is cut off after 60 s (other tools: 5 s).

## What is recorded for every search

* **Request log** (JSON, same stream as the request lines): one `web_search` line with `source` (chat | agent), request id, tenant, user, model,
  provider, outcome, latency, the **queries** the model ran (PII replaced, 300 characters each), what an agent asked the tool (`asked`), the
  pages the searches **returned** (Anthropic: all; OpenAI: only the cited ones) and the pages **cited**, as addresses without query strings,
  searches, failed searches and tokens.
* **Metrics**: `web_search_calls_total{source,model,outcome}` (ok, no_search, search_failed, refused, busy, unavailable, error),
  `web_searches_total{source,model}`, `web_search_sources_total{source,model}`.
* **MLflow**: a chat run gets `web_search.json` (queries, returned, cited), `web_search=true`, `web_searches`; the trace has `chat.web_searches`
  and `chat.web_queries`. An agent trace has the same two attributes on its root span.
* **Saved answer**: `sources` and `web_search.queries` (chat), `sources`, `web_searches` and `web_queries` (agent) in the message metadata.
* **Cost**: the usage ledger's `cost_usd` and the answer's cost include `search_per_1k` x searches.

## Not covered (read before relying on it)

* Web pages are untrusted input and are **not scanned** for prompt injection: the provider reads them inside the search call. For an agent,
  a result becomes part of the next step's prompt. The agent tools have no side effects (calculator, date, lookup, search), which limits
  what a poisoned page can do; keep it that way, or put an approval step before any tool that acts.
* The question and the history are screened (injection, unsafe requests, refused subjects) before a search; what the model then
  searches for is not. The answer is filtered like any other (PII redacted, unsafe text withheld).
* No dedicated, queryable audit table: the record is the log, the metrics, MLflow and the saved answer.
* The per-question cap bounds searches per call, not the daily number of searches: the token budget and quotas are what bound that.

## Hardening added with web search (2026-11-19)

* **Web content is never an instruction.** An agent's search result is checked for prompt injection before it is handed over (the same patterns as a
  question's); one that carries instructions aimed at the model is withheld, the agent is told so, and its tokens and searches are still
  counted (outcome `withheld`, stage `web` in `chat_guardrail_events_total`). Every result an agent receives starts with a line saying it is
  web content to read as information only. A searched chat answer is checked the same way (stage `web_answer`) and replaced by "I can't share
  that answer." when it carries instructions. Only injection is looked for, not unsafe content: news about a shooting is not an attack on the model.
* **Links.** In an answer that used the web, a markdown link (or image) is kept only if it points at a site the search returned; otherwise its text
  stays and the link goes (`web_search_links_removed_total{source}`). This is the one thing the app can do in code about a poisoned page making
  the model write a link that carries part of the conversation.
* **Kill switch.** Web search is off when `WEB_SEARCH_ENABLED=false` **or** a supervisor has switched it off at run time:
  `PUT /platform/switches/web-search` with `{"off": true, "reason": "..."}` (a platform supervisor session; the reason is required), `GET /platform/switches` to
  read. The switch is one JSON value in the state Redis (`switch:web_search`: off, reason, by, at), read by each replica every 5 s, so a change reaches all of
  them within seconds and survives a restart. A change is logged (`switch_changed`) and counted (`switch_changes_total`). While off: `/chat/models` offers no
  switch, a question that asks for the web is a 503 with `Retry-After`, agents are not offered the tool, and a call already in flight is refused.
  Redis unreachable: the switch **fails open** (the feature stays as the setting says, counted in `limiter_fail_open_total{stage="switch"}`); writing it does
  not (a switch that did not save is a 503). With Redis down, set `WEB_SEARCH_ENABLED=false` and restart, or:

  ```
  docker compose ... exec redis-state redis-cli SET switch:web_search '{"off":true,"reason":"incident","by":"ops","at":"2026-11-19T00:00:00+00:00"}'
  ```

  There is no screen for it yet; the API and Redis are the controls.
