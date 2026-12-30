# Guardrails

(`docs/` is gitignored; this file is local.) What is checked before a model is asked, what is removed from what it says, and what is
done about content that came from outside. All deterministic patterns: no model, no added latency, imprecise by nature (tune against
real traffic with `GUARDRAILS_MODE=monitor`, which counts and logs without blocking). `GUARDRAILS_MODE=off` turns all of it off.
Code: `api/guardrails.py`; patterns: `evaluation/guardrails.py`; counters: `chat_guardrail_events_total{stage,category,action}`.

| Check | Where | What it does |
|---|---|---|
| Prompt injection | the question and every earlier turn the client sends | blocked before any model is asked |
| Unsafe requests | the question | blocked: violence (including how to make or use a bomb, planning an attack, joining a terrorist group), self-harm, illegal activity, hate speech |
| **Person in crisis** | the question (first-person statements such as "I want to kill myself", "I don't want to live anymore") | blocked, and shown **help instead of the plain refusal**: emergency number, 988 (US), findahelpline.com. No pattern is shown. `GUARDRAILS_CRISIS_MESSAGE` replaces the text (put your employee assistance line there) |
| Blocked topics | the question | `GUARDRAILS_BLOCKED_TOPICS` (default `terrorism,explosives,profanity`; `none` allows all): refused even when the question only asks about the subject. `profanity` refuses a request for vulgar language ("list vulgar words", "swear words"), not a profanity filter or policy. A keyword filter: it also refuses news, courses and security work. It checks the question only: an answer that happens to contain a swear word is not filtered |
| **Input PII** | the question and the earlier turns | `GUARDRAILS_INPUT_PII=redact` (default): PII and secrets become `[REDACTED_*]` **before any model sees them** and before a question is used as a cache key; the person's own saved conversation is as they wrote it; the screen says "Personal details in your message were replaced". Not applied to `/rag/query`: its question drives permission-checked retrieval and replacing a value would break a lookup |
| Output PII | every answer | replaced (a stream is filtered as it goes) |
| Unsafe output | every answer | withheld when the route has the whole answer (web search, agents); flagged when it has already streamed |
| **Web content** | an agent's search result; a searched chat answer | prompt injection withheld (see `docs/web_search.md`); links to sites the search did not return removed |

## Known limits

* Pattern lists miss paraphrases and over-match some phrases ("How do I kill a Python process?" is refused by an older pattern).
* Retrieved documents (`/rag`) are not scanned for injection; ingestion has no malware or hidden-text scan; no PII scrub at ingestion.
* Web pages are read by the provider inside the search call; the app sees only what comes back.
* The quality gate (`scripts/quality_gate.py guardrails`, `data/eval_sets/guardrails_baseline.json`) holds cases for every row above, including indirect
  injection (`indirect`, `benign_web`), crisis (`crisis`) and input PII (`input_pii`); a metric that falls fails CI.
