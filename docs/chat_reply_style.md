# Chat reply style: Precise, Balanced, Creative, Custom

Plain chat lets a person say how the model should answer, without knowing any model terms. The chat's header shows one chip with
the model and the style ("Haiku_model · Balanced"); it opens and closes a **panel at the left of the conversation, under the header** with the
model (a dropdown, so a long list of models stays tidy), the three presets (as cards) and Custom. The panel sits beside the chat, so the conversation stays in view; it is open to
start with on a wide screen, closed on a narrow one (where it would cover the chat and opens over it), and the choice is
remembered in the browser. There is no list of conversations beside the chat: History is its own tab.

## The presets (`core/reply_style.py`, server side)

| Preset | Temperature | Max reply | Also asks for |
|---|---|---|---|
| Precise | 0.3 | 1024 tokens | a system instruction: answer concisely and precisely, no filler |
| Balanced | 0.8 | 2048 tokens | nothing |
| Creative | 1.4 | 2048 tokens | a system instruction: be exploratory, offer alternatives and examples |

The numbers live on the server so they can be tuned without touching a screen, and so a client cannot invent a preset. **No
preset sets top p**: some providers (newer Claude models) refuse temperature and top p together.

A request with **no style** sends no parameters at all, exactly as before (the provider's own defaults). The screen always sends
one (Balanced to start), so for people using the app Balanced replaces the provider default.

## Custom

"Creativity" (temperature 0 to 2: the gateway's scale, which it halves for Anthropic, whose own is 0 to 1, so the whole slider means something on every provider), "Variety of wording" (top p 0.05 to 1) and "Reply length" (shown in words; 16 to 4096 tokens).
All three sliders are live as soon as Custom is chosen: they start at 0.8, 0.9 and 1024 and all three are sent. The server refuses a value outside its range and
holds the length to `CHAT_MAX_OUTPUT_TOKENS` (default 4096). Top k is **not** offered: it is not part of the OpenAI-style call the
app uses, and only some providers accept it.

Some models accept only one of temperature and top p. When a Custom request carries both and the provider refuses it (400), the
server asks **once more without top p** (creativity and length are kept) and the answer says so under it ("Variety of wording was
not applied…"; the `done` event carries `ignored_settings: ["top_p"]`). If that is refused too, or only one was set, the person
gets "The model did not accept those settings. Try a preset, or change only one of creativity and variety." A preset that fails
is reported as any other failure, with a reference, never blamed on the settings. A slider off its step would make the browser
call the form invalid and Send would do nothing, so values are snapped to their steps and the composer does not validate on send.

## The notice

"Who opened my chats" opens in a **dialog** over the page (Escape, the close button or a click outside closes it), so it never
pushes the conversation about. The one-line notice sits under the composer.

## Cache

An answer depends on the style, so it is part of what is cached: Precise and Balanced answers are cached under their own key (and
their own semantic-cache scope), so one style never gets another's answer. **Creative and Custom are not cached**, because the
same question is meant to give a different answer.

## What it shows after an answer

Under each answer: model, style, tokens with the provider's split ("15 tokens (11 sent, 4 written)") and the time. Above the
conversation: "This chat: 2 answers · 30 tokens", from the answers received in this session. Members see tokens, never dollars.
The API's `done` event carries `input_tokens`, `output_tokens` and `style` (the split is left out when the provider gives none).

## Agent chat

The same styles are on the agent screen ("How should it answer?", closed until opened), with one more card, **Agent's own**, which is
the default and sends nothing, so an agent runs exactly as its author made it. The choice is remembered apart from chat's: a style
chosen for chat never overrides an agent without being asked.

An agent run makes several model calls and every step answers in JSON that is validated and retried, so a style reaches only what
is safe (`core/reply_style.py`, read by `graphs/agent.py` and `graphs/supervisor.py` through a per-run context):

* **The wording of the final answer.** Precise and Creative add their sentence; Custom adds "about N words at most" (a length in
  words, from the Reply length slider). Every step of a registry agent is told how the final answer should read; it is only
  wording, so it cannot disturb a step that returns a tool call or a hand-off.
* **The temperature of the step that writes the answer, only.** In the built-in agent that is the answer node, never the router
  or the tool step (those stay at temperature 0). In a registry agent it is the step that has to answer (no tools or hand-offs
  left: the last step, or an agent that only answers); a step that may choose a tool keeps the agent's own temperature. The
  person's temperature replaces the agent's own on that step.
* **Never a token cap, never top p.** A cap would cut the JSON off and fail validation; top p is chat-only. Custom in agent chat
  shows Creativity and Reply length only.

A run answered in a person's style is not what the agent version was tested with, so it is marked: the response has `style`, the
trace gets a `[reply_style]` line, and the MLflow trace is tagged `reply_style=<name>`.

## What is recorded in MLflow (the conversation, per organization)

Every plain chat answer that completes is recorded in the **caller's own organization workspace** (`tenant_mlflow_workspace`: the
organization's own MLflow workspace, never another's; the default workspace only when authentication is off in local development),
in the experiment `experiment-chat`, as a run and a trace (`_record_chat`):

* the **run** `chat`: params `model`, the redacted question, `token_source`, and `reply_style` with the settings sent when a style
  was chosen; metrics `ttft_ms`, `latency_s`, `total_tokens`; artifacts `response.txt` and **`conversation.json`**: the
  conversation as the model saw it (`conversation_id`, `turn`, the earlier turns, this question, this answer);
* the **trace** `chat`: inputs `question`, `model`, **`history`** (the earlier turns) and `turn`, so any single trace can be read
  without the others; token usage; `chat.reply_style`; tags `application=chat`, `workspace` and, for a saved conversation,
  **`conversation_id`**; metadata for the user and the **session**.

**One conversation is one session.** A saved conversation's id is chosen when its first turn starts (`ChatHistorySession.planned_id`,
passed to the store when the turn is saved), so every turn, from the first, carries the same `conversation_id` tag and the same
`mlflow.trace.session`, whichever page or visit it came from. MLflow's Sessions view then shows the whole conversation, and
`tags.conversation_id = '<id>'` finds it. A chat that is not saved keeps the page's own session id and has no `conversation_id`.
Agent chat does the same on its `chat-agent` trace (the history the agent was shown is in the trace inputs).

Only **redacted** text is stored, for the earlier turns as for this one. The experiment is resolved before the model is asked: an
answer that could not be recorded is not given. Not recorded: an answer that failed, a request blocked by the guardrails, and an
answer served from the cache (it made no model call, so it has no run).

The run also carries **`cost_usd`** (metric) and the trace `chat.cost_usd`, when the provider's token split and a price in
`LLM_PRICING` are both known (unknown is not zero: nothing is logged without both). The organization's own total, by model, workspace
and person, is the usage ledger (`docs/usage_ledger.md`), which is what the platform supervisor's Usage page and the budgets read.

**The gateway's own trace is a different thing and is off** (`LLM_GATEWAY_TRACING`, below). The endpoints are shared by every
organization and live in one workspace (`default`), so a gateway trace would keep every organization's prompts and answers together,
outside the organization's own workspace, and cannot say which organization made a call.

The full record of a saved conversation is the one in PostgreSQL (`docs/chat_history.md`); MLflow holds the redacted copy for
review, evaluation and tracing.

## Not here

* **Long conversations** are still trimmed silently to the last 20 messages / 24,000 characters. Making that visible, and
  "Continue in a new chat" with a summary, is the next step.

## What the gateway does to the request (MLflow 3.16, read from its source)

* **Temperature is on a 0 to 2 scale** and the Anthropic adapter halves it, so the sliders and presets use 0 to 2.
* **Temperature and top p together are refused for Anthropic with a 422** ("Cannot set both 'temperature' and 'top_p'"). The
  retry without top p treats 400 and 422 alike.
* **`stream_options` is forwarded to Anthropic, which rejects it** ("Extra inputs are not permitted"), and the error arrives on the
  first read of the stream, not when the call is made. So it is not sent for a model whose provider is `anthropic`
  (`clients/llm.py: takes_stream_options`); the gateway's own streamed usage supplies the token count. For a model not in the
  gateway list the provider is unknown: it is sent, and the request is made again without it if the first read fails with that error.
